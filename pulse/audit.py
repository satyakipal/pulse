"""Audit trail of record activity, and the notifications it sends to every user.

audit:          one document per activity (created, updated, deleted) with who, when and
                what changed, grouped by record number.
notifications:  one document per (user, audit entry), with a read flag. Everyone except
                the person who did the work is notified.
"""
import re
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from pymongo import ASCENDING, DESCENDING

from .records import display_value
from .screens import ScreenRepository
from .util import oid, utcnow

PAGE_SIZE = 50
ACTION_LABELS = {"created": "Created", "updated": "Updated", "commented": "Commented",
                 "deleted": "Deleted", "emailed": "Emailed", "uploaded": "Bulk upload",
                 "bulk_updated": "Bulk update"}


def record_title(screen: dict, record: dict) -> str:
    """A short human title: a field named like title/subject/summary, else the longest text field."""
    from .screens import role_field

    fields = [f for f in ScreenRepository.fields(screen)
              if f["control"] == "text" and f["data_type"] == "string"]
    chosen = role_field(screen, "title")
    named = ([chosen] if chosen else []) + [
        f for f in fields if f is not chosen and not (f.get("role") and f["role"] != "title")
        and re.search(r"title|subject|summary|name", f["key"] + " " + f["label"], re.I)]
    rest = sorted((f for f in fields if f not in named), key=lambda f: -(f.get("max_char") or 0))
    for f in named + rest:
        value = record.get("data", {}).get(f["key"])
        if value:
            return str(value)[:140]
    return ""


REF_ID = re.compile(r"\bref(erence)?[\s_-]*(id|no|num|number)\b", re.I)
REF_TYPE = re.compile(r"\bref(erence)?[\s_-]*type\b", re.I)


def record_refs(screen: dict, record: dict) -> Dict[str, str]:
    """Ref ID and Ref Type of a record: the values of fields labelled like "Ref ID" /
    "Reference Type" (label or key), shown with the record in the audit trail."""
    from .screens import role_field

    out = {"ref_id": "", "ref_type": ""}
    data = record.get("data", {})
    for slot in ("ref_id", "ref_type"):
        f = role_field(screen, slot)
        if f and data.get(f["key"]) not in (None, "", []):
            out[slot] = display_value(f, data.get(f["key"]))[:80]
    for f in ScreenRepository.fields(screen, include_archived=True):
        if f.get("role") and f["role"] not in ("ref_id", "ref_type"):
            continue
        name = "%s %s" % (f["label"], f["key"].replace("_", " "))
        for slot, pattern in (("ref_id", REF_ID), ("ref_type", REF_TYPE)):
            if not out[slot] and pattern.search(name) and data.get(f["key"]) not in (None, "", []):
                out[slot] = display_value(f, data.get(f["key"]))[:80]
    return out


def add_refs(db, rows: List[dict]) -> List[dict]:
    """Fill ref_id/ref_type on entries logged before they were recorded, from the record."""
    missing = [a for a in rows if "ref_id" not in a]
    if not missing:
        return rows
    records = {r["_id"]: r for r in db.records.find({"_id": {"$in": [a["record_id"] for a in missing]}})}
    screens: Dict = {}
    for a in missing:
        rec = records.get(a["record_id"])
        if rec is None:
            a.update(ref_id="", ref_type="")
            continue
        if a["screen_id"] not in screens:
            screens[a["screen_id"]] = db.screens.find_one({"_id": a["screen_id"]})
        screen = screens[a["screen_id"]]
        a.update(record_refs(screen, rec) if screen else {"ref_id": "", "ref_type": ""})
    return rows


def _shown(field: dict, value) -> str:
    if field["control"] == "file":
        from .records import file_metas

        return ", ".join(m.get("original_name", "") for m in file_metas(value))
    if field["control"] in ("markdown", "textarea"):
        text = re.sub(r"\s+", " ", str(value or "")).strip()
        return (text[:80] + "…") if len(text) > 80 else text
    return display_value(field, value)


def describe_changes(screen: dict, before: Dict, after: Dict) -> List[dict]:
    """[{label, old, new}] for each field whose value changed."""
    out = []
    for f in ScreenRepository.fields(screen, include_archived=True):
        key = f["key"]
        if key not in after or before.get(key) == after.get(key):
            continue
        if not before and f["control"] == "auto_number":
            continue  # the number is already shown with every entry
        old, new = _shown(f, before.get(key)), _shown(f, after.get(key))
        if old == new and f["control"] != "file":
            continue
        if not before and new == "":
            continue
        out.append({"key": key, "label": f["label"], "old": old, "new": new})
    return out


def _can_see(user_doc: dict, db, record: dict) -> bool:
    """Notify only users who can view the record under menu access rules."""
    if not user_doc.get("menu_access"):
        return True  # by role: every active user can view
    try:
        from .perms import NONE, record_level
        from .users import User

        return record_level(User(user_doc), db, record) != NONE
    except RuntimeError:  # outside a request: fall back to notifying
        return True


NOTIFICATION_TTL_DAYS = 7


class AuditRepository:
    def __init__(self, db):
        self.db = db

    @staticmethod
    def ensure_indexes(db) -> None:
        db.audit.create_index([("at", DESCENDING)], name="at")
        db.audit.create_index([("record_id", ASCENDING), ("at", DESCENDING)], name="record_at")
        db.audit.create_index([("username", ASCENDING), ("at", DESCENDING)], name="user_at")
        db.notifications.create_index([("user_id", ASCENDING), ("read", ASCENDING),
                                       ("at", DESCENDING)], name="user_read_at")
        # Notifications (read and unread) are removed by MongoDB 7 days after they were made.
        db.notifications.create_index([("at", ASCENDING)], name="ttl_7d",
                                      expireAfterSeconds=NOTIFICATION_TTL_DAYS * 86400)

    # ---- writing ----
    def log(self, screen: dict, record: dict, user, action: str,
            changes: Optional[List[dict]] = None, notify: bool = True) -> dict:
        now = utcnow()
        entry = {
            "at": now, "action": action,
            "username": user.username,
            "user_name": getattr(user, "display_name", user.username),
            "screen_id": screen["_id"], "screen_slug": screen["slug"],
            "screen_name": screen["name"], "record_label": screen["record_label"],
            "record_id": record["_id"], "number": record.get("number"),
            "title": record_title(screen, record),
            **record_refs(screen, record),
            "changes": changes or [],
        }
        entry["_id"] = self.db.audit.insert_one(entry).inserted_id
        if not notify:
            return entry
        recipients = list(self.db.users.find({"active": True, "username": {"$ne": user.username}}))
        recipients = [u for u in recipients if _can_see(u, self.db, record)]
        docs = [{"user_id": u["_id"], "audit_id": entry["_id"], "record_id": record["_id"],
                 "number": entry["number"], "at": now, "read": False} for u in recipients]
        if docs:
            self.db.notifications.insert_many(docs)
        return entry

    def log_bulk(self, screen: dict, upload: dict, user, title: str, changes: List[dict],
                 can_see_record: dict, action: str = "uploaded", label: str = "Bulk upload") -> dict:
        """One audit entry and one notification per user for a whole bulk upload. The entry
        points at the upload (record_id = upload id, number = its reference)."""
        now = utcnow()
        entry = {"at": now, "action": action, "username": user.username,
                 "user_name": getattr(user, "display_name", user.username),
                 "screen_id": screen["_id"], "screen_slug": screen["slug"], "screen_name": screen["name"],
                 "record_label": label, "record_id": upload["_id"], "number": upload["ref"],
                 "title": title, "ref_id": "", "ref_type": "", "changes": changes, "bulk": True}
        entry["_id"] = self.db.audit.insert_one(entry).inserted_id
        recipients = [u for u in self.db.users.find({"active": True})
                      if _can_see(u, self.db, can_see_record)]
        docs = [{"user_id": u["_id"], "audit_id": entry["_id"], "record_id": upload["_id"],
                 "number": entry["number"], "at": now, "read": False}
                for u in recipients]
        if docs:
            self.db.notifications.insert_many(docs)
        return entry

    # ---- audit trail ----
    def search(self, date_from: Optional[datetime] = None, date_to: Optional[datetime] = None,
               q: str = "", username: str = "", action: str = "", page: int = 1,
               page_size: Optional[int] = PAGE_SIZE, since: Optional[datetime] = None,
               until: Optional[datetime] = None, exclude_screens: Optional[List] = None,
               cap: Optional[int] = None, stream: bool = False) -> Tuple[List[dict], int]:
        """Audit entries, newest first. date_from/date_to are GST calendar days; since/until
        are exact UTC instants (exports). page_size=None returns every match."""
        query: Dict = {}
        if since or until:
            query["at"] = {}
            if since:
                query["at"]["$gte"] = since
            if until:
                query["at"]["$lt"] = until
        elif date_from or date_to:
            from .timefmt import local_day_start_utc

            query["at"] = {}
            if date_from:
                query["at"]["$gte"] = local_day_start_utc(date_from)
            if date_to:
                query["at"]["$lt"] = local_day_start_utc(date_to + timedelta(days=1))
        if exclude_screens:
            query["screen_id"] = {"$nin": list(exclude_screens)}
        if username:
            query["username"] = username
        if action in ACTION_LABELS:
            query["action"] = action
        q = (q or "").strip()
        if q:
            pattern = {"$regex": re.escape(q), "$options": "i"}
            query["$or"] = [{"number": pattern}, {"title": pattern}, {"ref_id": pattern}, {"user_name": pattern},
                            {"changes.label": pattern}, {"changes.new": pattern}]
        from .paging import run_page

        rows, total = run_page(self.db.audit, query, ("at", DESCENDING), page, page_size, cap,
                               stream=stream)
        if stream:
            return rows, total  # entries since this version carry their refs
        return add_refs(self.db, rows), total

    def for_record(self, record_id) -> List[dict]:
        return list(self.db.audit.find({"record_id": record_id}).sort("at", DESCENDING))

    # ---- notifications ----
    def unread_count(self, user_id) -> int:
        return self.db.notifications.count_documents({"user_id": user_id, "read": False})

    def recent_groups(self, user_id, limit: int = 40, unread_only: bool = False) -> List[dict]:
        """Recent notifications grouped by record number, newest group first."""
        query = {"user_id": user_id}
        if unread_only:
            query["read"] = False
        notes = list(self.db.notifications.find(query).sort("at", DESCENDING).limit(limit))
        audits = {a["_id"]: a for a in self.db.audit.find(
            {"_id": {"$in": [n["audit_id"] for n in notes]}})}
        groups: Dict = {}
        order = []
        for n in notes:
            a = audits.get(n["audit_id"])
            if a is None:
                continue
            key = n["record_id"]
            if key not in groups:
                groups[key] = {"record_id": key, "number": a.get("number"), "title": a.get("title"),
                               "screen_slug": a.get("screen_slug"),
                               "record_label": a.get("record_label"), "items": [], "unread": 0,
                               "deleted": False}
                order.append(key)
            g = groups[key]
            g["items"].append({"id": n["_id"], "read": n["read"], "audit": a})
            g["unread"] += 0 if n["read"] else 1
            g["deleted"] = g["deleted"] or a["action"] == "deleted"
        return [groups[k] for k in order]

    def mark_record_read(self, user_id, record_id) -> int:
        return self.db.notifications.update_many(
            {"user_id": user_id, "record_id": record_id, "read": False},
            {"$set": {"read": True, "read_at": utcnow()}}).modified_count

    def notification(self, user_id, notification_id) -> Optional[dict]:
        _id = oid(notification_id)
        return self.db.notifications.find_one({"_id": _id, "user_id": user_id}) if _id else None

    def mark_all_read(self, user_id) -> int:
        return self.db.notifications.update_many(
            {"user_id": user_id, "read": False},
            {"$set": {"read": True, "read_at": utcnow()}}).modified_count
