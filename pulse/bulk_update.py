"""Bulk update: change the status and/or owner of many tickets of one ticket type at once.

Each ticket gets its own history line and audit entry (no notification); the whole run gets
one summary audit entry and one notification per user, like a bulk upload. Runs are kept in
db.bulk_updates with a reference UP-MM-YY-NNN.
"""
from typing import Dict, List, Optional

from pymongo import ReturnDocument

from .audit import AuditRepository, describe_changes, record_title
from .indexing import status_field, status_label
from .records import RecordRepository
from .timefmt import now_local
from .util import utcnow

MAX_ROWS = 500      # tickets listed (and updated) in one go


class UpdateError(ValueError):
    pass


def screens_of(db, parent_id) -> List:
    """Screen ids opened by the parent's sub menus, in menu order, no repeats."""
    out = []
    for m in db.menus.find({"parent_id": parent_id, "screen_id": {"$ne": None}}).sort("order", 1):
        if m["screen_id"] not in out:
            out.append(m["screen_id"])
    return out


def find(db, screen_ids: List, since, until, owner: str = "", status: str = "",
         status_key: str = "") -> (List[dict], int):
    query: Dict = {"screen_id": {"$in": screen_ids}, "deleted": {"$ne": True},
                   "created_at": {"$gte": since}}
    if until:
        query["created_at"]["$lt"] = until
    if owner:
        query.update(RecordRepository.owner_query(owner))
    if status and status_key:
        query["data." + status_key] = status
    total = db.records.count_documents(query, limit=MAX_ROWS + 1)
    rows = list(db.records.find(query).sort("created_at", -1).limit(MAX_ROWS))
    return rows, total


def _next_ref(db) -> str:
    local = now_local()
    doc = db.counters.find_one_and_update(
        {"screen_id": None, "field": "bulk_update_no", "period": local.strftime("%Y-%m")},
        {"$inc": {"seq": 1}}, upsert=True, return_document=ReturnDocument.AFTER)
    return "UP-%s-%03d" % (local.strftime("%m-%y"), doc["seq"])


def apply(db, records: RecordRepository, screen: dict, parent: dict, docs: List[dict], user,
          status: str = "", owner: str = "", owner_name=None, owners=None) -> dict:
    """Update the tickets; returns the stored run {ref, updated, unchanged, ...}."""
    sf = status_field(screen)
    if status:
        if sf is None:
            raise UpdateError("This ticket type has no Status field.")
        if status not in {o["value"] for o in sf.get("options", []) if o.get("active", True)}:
            raise UpdateError("Pick one of the listed statuses.")
    if owner and owner not in (owners or set()):
        raise UpdateError("Pick one of the listed users as owner.")
    if not status and not owner:
        raise UpdateError("Choose a new status, a new owner, or both.")
    if not docs:
        raise UpdateError("Tick at least one ticket.")
    name = owner_name or (lambda u: u)
    audit = AuditRepository(db)
    updated, unchanged = [], []
    for doc in docs:
        changes = []
        if status and doc.get("data", {}).get(sf["key"]) != status:
            before = dict(doc.get("data", {}))
            records.update(screen, doc, {sf["key"]: status}, {}, user)
            changes = describe_changes(screen, before, doc["data"])
        old_owner = records.owner_of(doc)
        if owner and records.set_owner(doc, owner, user):
            changes.append({"key": "owner", "label": "Owner", "old": name(old_owner), "new": name(owner)})
        if changes:
            audit.log(screen, doc, user, "updated", changes, notify=False)
            updated.append({"id": doc["_id"], "number": doc.get("number"), "title": record_title(screen, doc)})
        else:
            unchanged.append(doc.get("number"))
    run = {"ref": _next_ref(db), "at": utcnow(), "username": user.username,
           "parent_id": parent["_id"], "screen_id": screen["_id"],
           "status": status, "status_label": status_label(sf, status) if status else "",
           "owner": owner, "owner_name": name(owner) if owner else "",
           "updated": updated, "unchanged": unchanged}
    run["_id"] = db.bulk_updates.insert_one(run).inserted_id
    if updated:
        what = []
        if status:
            what.append({"key": "status", "label": "Status", "old": "", "new": run["status_label"]})
        if owner:
            what.append({"key": "owner", "label": "Owner", "old": "", "new": run["owner_name"]})
        what.append({"key": "tickets", "label": "Tickets", "old": "",
                     "new": "%d updated: %s" % (len(updated), ", ".join(u["number"] or "" for u in updated[:20])
                                                + (" …" if len(updated) > 20 else ""))})
        audit.log_bulk(screen, run, user, "%d %s tickets" % (len(updated), parent["name"]), what,
                       updated and docs[0], action="bulk_updated", label="Bulk update")
    return run


def get(db, run_id) -> Optional[dict]:
    return db.bulk_updates.find_one({"_id": run_id})
