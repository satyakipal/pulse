"""Records entered through configured screens, with validation built from field definitions."""
import hashlib
import os
import re
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from pymongo import ASCENDING, DESCENDING, ReturnDocument
from werkzeug.utils import secure_filename

from .indexing import derived, norm_key
from .paging import run_page
from .screens import MULTI_CONTROLS, OPTION_CONTROLS, UNIQUE_CONTROLS, ScreenRepository
from .util import new_id, oid, utcnow

PAGE_SIZE = 25


def file_metas(value) -> List[dict]:
    """Attachment metas of a file field value: one dict, or a list when multiple files are allowed."""
    if isinstance(value, dict):
        return [value] if value.get("path") else []
    if isinstance(value, list):
        return [m for m in value if isinstance(m, dict) and m.get("path")]
    return []


def user_directory() -> Dict[str, dict]:
    """username -> {name, active} for every portal user, cached for the request."""
    try:
        from flask import g

        from .db import get_db

        if "pulse_users" not in g:
            g.pulse_users = {u["username"]: {"name": u.get("display_name") or u["username"],
                                             "active": u.get("active", True),
                                             "role": u.get("role", "")}
                             for u in get_db().users.find({}, {"username": 1, "display_name": 1,
                                                                "active": 1, "role": 1})}
        return g.pulse_users
    except RuntimeError:  # outside a Flask app or request
        return {}


def user_choices(editors_only: bool = True) -> List[Tuple[str, str]]:
    """Active users as (username, display name), sorted by name. User fields offer editors
    only (no viewers, no Super Admins); list filters pass editors_only=False."""
    users = user_directory()
    return sorted(((u, d["name"]) for u, d in users.items()
                   if d["active"] and (not editors_only or d.get("role") == "editor")),
                  key=lambda x: x[1].lower())


def coerce_value(field: dict, raw: str) -> Tuple[object, Optional[str]]:
    """Convert a submitted string to the field's data type. Returns (value, error)."""
    raw = (raw or "").strip() if field["control"] not in ("textarea", "markdown") else (raw or "")
    dt, control = field["data_type"], field["control"]
    if raw == "" or (raw.strip() == "" and control in ("textarea", "markdown")):
        return None, None
    if control == "user":
        user = user_directory().get(raw)
        if not user or not user["active"]:
            return None, "Choose a user from the list."
        return raw, None
    if control in OPTION_CONTROLS:
        valid = {o["value"] for o in field.get("options", [])}
        if raw not in valid:
            return None, "Choose one of the listed options."
        return raw, None
    if dt == "string":
        if field.get("max_char") and len(raw) > field["max_char"]:
            return None, "Use %d characters or fewer." % field["max_char"]
        return raw, None
    if dt == "integer":
        if not re.match(r"^-?\d+$", raw):
            return None, "Enter a whole number."
        return int(raw), None
    if dt == "decimal":
        try:
            return float(raw), None
        except ValueError:
            return None, "Enter a number."
    if dt == "boolean":
        return raw.lower() in ("1", "true", "on", "yes"), None
    if dt == "date":
        try:
            return datetime.strptime(raw, "%Y-%m-%d"), None
        except ValueError:
            return None, "Enter a date as YYYY-MM-DD."
    if dt == "datetime":
        for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"):
            try:
                return datetime.strptime(raw, fmt), None
            except ValueError:
                pass
        return None, "Enter a date and time."
    return raw, None


def coerce_multi(field: dict, raws: List[str], keep: Optional[list] = None
                 ) -> Tuple[Optional[list], Optional[str]]:
    """Validate a multi-select submission. Retired values already stored are kept."""
    active = {o["value"] for o in field.get("options", []) if o.get("active", True)}
    keep = set(keep or [])
    out = []
    for raw in raws:
        raw = (raw or "").strip()
        if not raw or raw in out:
            continue
        if raw not in active and raw not in keep:
            return None, "Choose from the listed options."
        out.append(raw)
    order = [o["value"] for o in field.get("options", [])]
    out.sort(key=lambda v: order.index(v) if v in order else len(order))
    return (out or None), None


def parse_table(field: dict, form) -> Tuple[List[dict], List[dict], Optional[str]]:
    """Rows of a table field from the form: (clean rows, raw rows for re-display, error).

    Inputs are named <key>__<row>__<column>; each row also sends <key>__<row>__row so
    rows whose cells are all unticked checkboxes still count. Empty rows are dropped.
    """
    key = field["key"]
    marker = re.compile(r"^%s__(\d+)__row$" % re.escape(key))
    indices = sorted({int(m.group(1)) for k in form.keys() for m in [marker.match(k)] if m})
    rows, raw_rows, error = [], [], None
    for idx in indices:
        row, raw_row, filled = {}, {}, False
        for col in field.get("columns", []):
            name = "%s__%d__%s" % (key, idx, col["key"])
            if col["control"] in MULTI_CONTROLS:
                raws = form.getlist(name) if hasattr(form, "getlist") else [form.get(name)]
                raw_row[col["key"]] = [r for r in raws if r]
                value, err = coerce_multi(col, raws)
            elif col["control"] == "checkbox":
                value, err = form.get(name) in ("1", "on", "true"), None
                raw_row[col["key"]] = "1" if value else ""
                filled = filled or value
                row[col["key"]] = value
                continue
            else:
                raw = form.get(name, "")
                raw_row[col["key"]] = raw
                value, err = coerce_value(col, raw)
            if err and not error:
                error = "Row %d, %s: %s" % (len(raw_rows) + 1, col["label"], err)
            if value not in (None, "", []):
                filled = True
            row[col["key"]] = value
        if not filled:
            continue
        raw_rows.append(raw_row)
        for col in field.get("columns", []):
            if col.get("required") and row.get(col["key"]) in (None, "", []) and not error:
                error = "Row %d: %s is required." % (len(raw_rows), col["label"])
        rows.append(row)
    return rows, raw_rows, error


def table_rows(field: dict, value) -> List[List[str]]:
    """Display strings for each row of a stored table value."""
    out = []
    for row in value or []:
        if isinstance(row, dict):
            out.append([display_value(c, row.get(c["key"])) for c in field.get("columns", [])])
    return out


def form_value(field: dict, value) -> str:
    """Format a stored value for an HTML input."""
    if value is None:
        return ""
    if field["control"] in MULTI_CONTROLS + ("table",):
        return value  # lists are rendered by the template
    if field["data_type"] == "date" and isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if field["data_type"] == "datetime" and isinstance(value, datetime):
        return value.strftime("%Y-%m-%dT%H:%M")
    return str(value)


def _num(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip()) if str(value).strip() else None
    except ValueError:
        return None


def calc_value(field: dict, data: Dict):
    """Result of a calculated field from the record's data, or None if an input is missing."""
    cfg = field.get("calc") or {}
    a, b = data.get(cfg.get("a")), data.get(cfg.get("b"))
    if isinstance(a, datetime) or isinstance(b, datetime):
        if not (isinstance(a, datetime) and isinstance(b, datetime)):
            return None
        seconds = (a.replace(tzinfo=None) - b.replace(tzinfo=None)).total_seconds()
        result = seconds / {"minutes": 60, "hours": 3600, "days": 86400}.get(cfg.get("unit") or "minutes", 60)
    else:
        x, y = _num(a), _num(b)
        if x is None or y is None:
            return None
        op = cfg.get("op")
        if op == "+":
            result = x + y
        elif op == "-":
            result = x - y
        elif op == "*":
            result = x * y
        elif op == "/":
            if y == 0:
                return None
            result = x / y
        else:
            return None
    result = round(result, int(cfg.get("decimals", 2)))
    return int(result) if float(result).is_integer() else result


def apply_calculated(screen: dict, data: Dict) -> None:
    """Fill every calculated field; twice, so one may use another."""
    calcs = [f for f in ScreenRepository.fields(screen) if f["control"] == "calculated"]
    for _ in range(2):
        for f in calcs:
            data[f["key"]] = calc_value(f, data)


def display_value(field: dict, value) -> str:
    """Format a stored value for tables and read-only views."""
    if value is None or value == "" or value == []:
        return ""
    if field["control"] in MULTI_CONTROLS or isinstance(value, list) and field["control"] in OPTION_CONTROLS:
        return ", ".join(display_value(dict(field, control="dropdown"), v)
                         for v in (value if isinstance(value, list) else [value]))
    if field["control"] == "user":
        user = user_directory().get(value)
        return (user["name"] + ("" if user["active"] else " (disabled)")) if user else str(value)
    if field["control"] == "table":
        rows = table_rows(field, value)
        return "; ".join(" · ".join(v for v in r if v) for r in rows)
    if field["control"] in OPTION_CONTROLS:
        for o in field.get("options", []):
            if o["value"] == value:
                return o["label"] + ("" if o["active"] else " (retired)")
        return str(value)
    if field["control"] == "calculated":
        unit = (field.get("calc") or {}).get("unit")
        return "%s%s" % (value, (" " + unit) if unit else "")
    if field["data_type"] == "boolean":
        return "Yes" if value else "No"
    if field["data_type"] == "date" and isinstance(value, datetime):
        return value.strftime("%d %b %Y")
    if field["data_type"] == "datetime" and isinstance(value, datetime):
        return value.strftime("%d %b %Y %I:%M %p")
    if field["data_type"] == "file":
        return ", ".join(m.get("original_name", "") for m in file_metas(value))
    return str(value)


_LEVELS = [(re.compile(r"\b(p|sev(erity)?|priority) ?-?1\b", re.I), "red"),
           (re.compile(r"\b(p|sev(erity)?|priority) ?-?2\b", re.I), "amber"),
           (re.compile(r"\b(p|sev(erity)?|priority) ?-?3\b", re.I), "blue"),
           (re.compile(r"\b(p|sev(erity)?|priority) ?-?[4-9]\b", re.I), "grey"),
           (re.compile(r"^no\b|\bnone\b|no impact|^n/?a$", re.I), "grey"),
           (re.compile(r"critical|blocker|urgent|\bhigh\b|\bmajor\b|full", re.I), "red"),
           (re.compile(r"medium|moderate|partial", re.I), "amber"),
           (re.compile(r"\blow\b|minor", re.I), "blue")]
_STATUS_COLORS = {"closed": "green", "progress": "amber", "pending": "pink", "open": "indigo"}
_PALETTE = ("indigo", "blue", "pink", "amber", "green", "red", "grey")


def auto_color(field: dict, option: dict, index: int) -> str:
    """Colour of an option nobody gave a colour (e.g. lists made with "Paste values"):
    Status options by their meaning (closed green, in progress amber, pending pink, open
    indigo, cancelled grey); severity-like labels by level; anything else from a fixed
    palette by the option's position, so the same option always has the same colour."""
    from .indexing import STATUS_RX, status_group

    label = option.get("label") or str(option.get("value", ""))
    is_status = field.get("role") == "status" or (not field.get("role") and (
        field.get("key") == "status" or STATUS_RX.search(field.get("label", ""))))
    if is_status:
        if option.get("group") == "cancelled" or (not option.get("group") and re.search(r"cancel|reject", label, re.I)):
            return "grey"
        return _STATUS_COLORS.get(status_group(label, field), "indigo")
    for rx, color in _LEVELS:
        if rx.search(label):
            return color
    return _PALETTE[index % len(_PALETTE)]


def chip_class(field: dict, value) -> str:
    """CSS class for a dropdown value: the option's colour, else an automatic one."""
    for i, o in enumerate(field.get("options", [])):
        if o["value"] == value:
            return "chip-c-%s" % (o.get("color") or auto_color(field, o, i))
    return "chip-%s" % re.sub(r"[^a-z0-9_]", "", str(value).lower())


class RecordRepository:
    def __init__(self, db, upload_root: str):
        self.db = db
        self.col = db.records
        self.upload_root = upload_root

    @staticmethod
    def ensure_indexes(db) -> None:
        db.records.create_index([("screen_id", ASCENDING), ("created_at", DESCENDING)],
                                name="screen_created")
        db.records.create_index([("screen_id", ASCENDING), ("number", ASCENDING)], name="screen_number")
        # Scale indexes (see docs/capacity.md): ID lookups, time windows, status groups, owners.
        db.records.create_index([("keys", ASCENDING)], name="id_keys")
        db.records.create_index([("created_at", DESCENDING)], name="created")
        db.records.create_index([("closed_at", DESCENDING)], name="closed", sparse=True)
        db.records.create_index([("reopened_at", DESCENDING)], name="reopened", sparse=True)
        db.records.create_index([("sgroup", ASCENDING), ("screen_id", ASCENDING)], name="sgroup_screen")
        db.records.create_index([("owner", ASCENDING), ("created_at", DESCENDING)], name="owner_created")
        db.counters.create_index([("screen_id", ASCENDING), ("field", ASCENDING),
                                  ("period", ASCENDING)], unique=True, name="uniq_counter")
        for screen in db.screens.find({"fields.unique": True}, {"fields": 1}):
            RecordRepository.index_unique(db, screen)

    @staticmethod
    def index_unique(db, screen: dict) -> None:
        """Index the unique-identifier fields, so the duplicate check stays fast."""
        for f in screen.get("fields", []):
            if f.get("unique"):
                db.records.create_index([("data." + f["key"], ASCENDING)], name="u_" + f["key"], sparse=True)

    def get(self, screen: dict, record_id) -> Optional[dict]:
        _id = oid(record_id)
        if not _id:
            return None
        return self.col.find_one({"_id": _id, "screen_id": screen["_id"], "deleted": {"$ne": True}})

    def count(self, screen_id) -> int:
        return self.col.count_documents({"screen_id": screen_id, "deleted": {"$ne": True}})

    def delete(self, record: dict, user) -> None:
        """Soft delete: hidden everywhere, kept in the database and on disk for audit."""
        now = utcnow()
        self.col.update_one({"_id": record["_id"]}, {
            "$set": {"deleted": True, "deleted_at": now, "deleted_by": user.username},
            "$push": {"history": {"at": now, "by": user.username, "action": "deleted"}}})

    def files(self, screen: dict, record: dict) -> List[Tuple[dict, dict]]:
        """(field, attachment meta) for each file field that has a file."""
        out = []
        for f in ScreenRepository.fields(screen, include_archived=True):
            if f["control"] == "file":
                for meta in file_metas(record.get("data", {}).get(f["key"])):
                    out.append((f, meta))
        return out

    def file_path(self, meta: dict) -> Optional[str]:
        root = os.path.realpath(self.upload_root)
        path = os.path.realpath(os.path.join(root, meta["path"]))
        if not path.startswith(root + os.sep) or not os.path.isfile(path):
            return None
        return path

    # Record numbers: <MM>-<YY>-<ACRONYM>-<NNN>, e.g. 12-26-IM-001. The running number is
    # kept per acronym and per month (GST), so it starts again at 001 every new month.
    @staticmethod
    def _period():
        from .timefmt import now_local

        local = now_local()
        return local, local.strftime("%Y-%m")

    @staticmethod
    def _number(local, acronym: str, seq: int) -> str:
        return "%s-%s-%s-%03d" % (local.strftime("%m"), local.strftime("%y"), acronym, seq)

    def next_number(self, acronym: str, at: Optional[datetime] = None) -> str:
        """Next number of the month of `at` (UTC; default now) in the portal time zone."""
        acronym = (acronym or "REC").upper()
        if at is not None:
            from .timefmt import to_local

            local = to_local(at)
            period = local.strftime("%Y-%m")
        else:
            local, period = self._period()
        doc = self.db.counters.find_one_and_update(
            {"screen_id": None, "field": "record_no:" + acronym, "period": period},
            {"$inc": {"seq": 1}}, upsert=True, return_document=ReturnDocument.AFTER)
        return self._number(local, acronym, doc["seq"])

    def preview_number(self, acronym: str) -> str:
        acronym = (acronym or "REC").upper()
        local, period = self._period()
        doc = self.db.counters.find_one({"screen_id": None, "field": "record_no:" + acronym,
                                         "period": period})
        return self._number(local, acronym, (doc["seq"] if doc else 0) + 1)

    # ---- validation ----
    def validate(self, screen: dict, form, files, record: Optional[dict] = None
                 ) -> Tuple[Dict, Dict[str, str], Dict[str, object]]:
        """Return (data, errors, uploads) for a submitted form."""
        data, errors, uploads = {}, {}, {}
        current = (record or {}).get("data", {})
        for field in ScreenRepository.fields(screen):
            key, control = field["key"], field["control"]
            if control in ("auto_number", "calculated"):
                continue
            if record is not None and field.get("locked"):
                continue  # fixed once the record is created
            if control == "file" and field.get("multiple"):
                picked = [u for u in (files.getlist(key) if files else []) if u and u.filename]
                bad = [u.filename for u in picked if field.get("accept") and
                       os.path.splitext(u.filename)[1].lower() not in field["accept"].split(",")]
                removed = set(form.getlist(key + "__remove")) if hasattr(form, "getlist") else set()
                kept = [m for m in file_metas(current.get(key)) if m["path"] not in removed]
                if bad:
                    errors[key] = "Allowed file types: %s" % field["accept"]
                elif field.get("required") and not kept and not picked:
                    errors[key] = "Attach at least one file."
                else:
                    if picked:
                        uploads[key] = picked
                    if removed or not isinstance(current.get(key), list):
                        data[key] = kept
                continue
            if control == "file":
                upload = files.get(key) if files else None
                if upload and upload.filename:
                    ext = os.path.splitext(upload.filename)[1].lower()
                    if field.get("accept") and ext not in field["accept"].split(","):
                        errors[key] = "Allowed file types: %s" % field["accept"]
                    else:
                        uploads[key] = upload
                elif field.get("required") and not current.get(key):
                    errors[key] = "Attach a file."
                continue
            if control == "checkbox":
                data[key] = form.get(key) in ("1", "on", "true")
                continue
            if control in MULTI_CONTROLS:
                raws = form.getlist(key) if hasattr(form, "getlist") else [form.get(key)]
                value, error = coerce_multi(field, raws, keep=current.get(key))
                if error:
                    errors[key] = error
                    data[key] = [r for r in raws if r]
                elif value is None and field.get("required"):
                    errors[key] = "Choose at least one."
                else:
                    data[key] = value
                continue
            if control == "table":
                rows, raw_rows, error = parse_table(field, form)
                if error:
                    errors[key] = error
                    data[key] = raw_rows
                elif not rows and field.get("required"):
                    errors[key] = "Add at least one row."
                else:
                    data[key] = rows
                continue
            raw = form.get(key, "")
            if control == "user" and raw and raw == current.get(key):
                data[key] = raw  # keep a user who was disabled later
                continue
            if control in OPTION_CONTROLS and raw and raw == current.get(key):
                data[key] = raw  # keep a value whose option was retired later
                continue
            if control in OPTION_CONTROLS and raw:
                active = {o["value"] for o in field["options"] if o["active"]}
                if raw not in active:
                    errors[key] = "Choose one of the listed options."
                    continue
            value, error = coerce_value(field, raw)
            if error:
                errors[key] = error
            elif value is None and field.get("required"):
                errors[key] = "This field is required."
            else:
                data[key] = value
        if not errors:
            self._check_unique(screen, data, record, errors)
        return data, errors, uploads

    def _check_unique(self, screen: dict, data: Dict, record: Optional[dict], errors: Dict) -> None:
        """The fields flagged "unique" together identify a record: no two records of the screen
        may share all their values (case and spaces ignored for text)."""
        fields = unique_fields(screen)
        if not fields:
            return
        current = (record or {}).get("data", {})
        query: Dict = {"screen_id": screen["_id"], "deleted": {"$ne": True}}
        for f in fields:
            v = data.get(f["key"], current.get(f["key"]))
            if v in (None, "", []):
                return  # incomplete key: nothing to compare
            if isinstance(v, str):
                query["data." + f["key"]] = {"$regex": "^%s$" % re.escape(v.strip()), "$options": "i"}
            else:
                query["data." + f["key"]] = v
        if record is not None:
            query["_id"] = {"$ne": record["_id"]}
        clash = self.col.find_one(query, {"number": 1})
        if clash:
            names = " + ".join(f["label"] for f in fields)
            for f in fields:
                errors[f["key"]] = "This %s is already used by %s." % (names, clash.get("number") or "another record")

    # ---- writes ----
    def create(self, screen: dict, data: Dict, uploads: Dict, user, acronym: str = "",
               menu_id=None, owner: Optional[str] = None, at: Optional[datetime] = None,
               via: Optional[dict] = None) -> dict:
        """Save a new record. Bulk uploads pass `at`, the ticket's own date (UTC), which sets
        its number month and created date, and `via`, where it came from."""
        now = utcnow()
        when = at or now
        number = self.next_number(acronym, at)
        for field in ScreenRepository.fields(screen):
            if field["control"] == "auto_number":
                data[field["key"]] = number  # auto-number fields show the record number
        apply_calculated(screen, data)
        doc = {"screen_id": screen["_id"], "screen_version": screen.get("version", 1),
               "menu_id": menu_id, "number": number, "data": data,
               **derived(screen, number, data, None, when),
               "created_at": when, "updated_at": now,
               "created_by": user.username, "updated_by": user.username,
               "owner": owner or user.username,
               "history": [dict({"at": now, "by": user.username, "action": "created"},
                                **({"via": "bulk upload"} if via else {}))],
               "comments": []}
        if via:
            doc.update(bulk_id=via.get("bulk_id"), bulk_row=via.get("row"), imported_at=now)
        doc["_id"] = self.col.insert_one(doc).inserted_id
        if uploads:
            self._store_files(screen, doc, uploads, user)
            self.col.update_one({"_id": doc["_id"]}, {"$set": {"data": doc["data"]}})
        return doc

    def update(self, screen: dict, record: dict, data: Dict, uploads: Dict, user) -> None:
        now = utcnow()
        before = record.get("data", {})
        merged = dict(before)
        merged.update(data)
        apply_calculated(screen, merged)
        record["data"] = merged
        self._store_files(screen, record, uploads, user)
        changes = {k: [before.get(k), v] for k, v in record["data"].items() if before.get(k) != v}
        changed_keys = sorted(changes)
        extra = derived(screen, record.get("number"), record["data"], record, now)
        record.update(extra)
        self.col.update_one({"_id": record["_id"]}, {
            "$set": dict(extra, data=record["data"], updated_at=now, updated_by=user.username,
                         screen_version=screen.get("version", 1)),
            "$push": {"history": {"at": now, "by": user.username, "action": "updated",
                                  "fields": changed_keys}}})

    def _store_files(self, screen: dict, record: dict, uploads: Dict, user) -> None:
        if not uploads:
            return
        folder = os.path.join(self.upload_root, screen["slug"], str(record["_id"]))
        os.makedirs(folder, exist_ok=True)
        for key, picked in uploads.items():
            field = next(f for f in screen["fields"] if f["key"] == key)
            many = isinstance(picked, list)
            if many:
                existing = file_metas(record["data"].get(key))
                record["data"][key] = list(existing)
            for upload in (picked if many else [picked]):
                stored = target_filename(record.get("number"), field, upload.filename)
                if many:
                    taken = {m["stored_name"] for m in record["data"][key]}
                    base, ext = os.path.splitext(stored)
                    n = len(record["data"][key]) + 1
                    stored = "%s_%d%s" % (base, n, ext)
                    while stored in taken:
                        n += 1
                        stored = "%s_%d%s" % (base, n, ext)
                stamp = utcnow().strftime("%Y%m%dT%H%M%S%f")
                path = os.path.join(folder, "%s__%s" % (stamp, stored))
                sha = hashlib.sha256()
                upload.stream.seek(0)
                with open(path, "wb") as out:
                    for chunk in iter(lambda: upload.stream.read(65536), b""):
                        sha.update(chunk)
                        out.write(chunk)
                meta = {"original_name": secure_filename(upload.filename) or "file",
                        "stored_name": stored,
                        "path": os.path.relpath(path, self.upload_root),
                        "size": os.path.getsize(path), "sha256": sha.hexdigest(),
                        "content_type": upload.mimetype, "uploaded_by": user.username,
                        "uploaded_at": utcnow()}
                self.db.attachments.insert_one(dict(meta, record_id=record["_id"],
                                                    screen_id=screen["_id"], field=key))
                if many:
                    record["data"][key].append(meta)
                else:
                    record["data"][key] = meta

    # ---- ownership ----
    @staticmethod
    def owner_of(record: dict) -> str:
        """Records created before owners existed belong to their creator."""
        return record.get("owner") or record.get("created_by", "")

    def set_owner(self, record: dict, username: str, user) -> bool:
        """Change the owner. Returns True when it changed."""
        if not username or username == self.owner_of(record):
            return False
        now = utcnow()
        self.col.update_one({"_id": record["_id"]}, {
            "$set": {"owner": username, "updated_at": now, "updated_by": user.username},
            "$push": {"history": {"at": now, "by": user.username, "action": "updated",
                                  "fields": ["owner"]}}})
        record["owner"] = username
        return True

    @staticmethod
    def owner_query(username: str) -> Dict:
        return {"$or": [{"owner": username},
                        {"owner": {"$in": [None, ""]}, "created_by": username}]}

    def owned(self, username: str, since: Optional[datetime] = None,
              until: Optional[datetime] = None, statuses: Optional[List[Dict]] = None,
              screen_id=None, page: int = 1, page_size: Optional[int] = PAGE_SIZE,
              screen_ids: Optional[List] = None, cap: Optional[int] = None,
              stream: bool = False, exclude: Optional[Dict] = None) -> Tuple[List[dict], int]:
        """Records owned by a user, across screens, newest first.

        statuses: [{"data.<key>": value}, ...] alternatives (status keys differ by screen).
        """
        clauses = [{"deleted": {"$ne": True}}, self.owner_query(username)]
        if since is not None or until is not None:
            rng = {}
            if since is not None:
                rng["$gte"] = since
            if until is not None:
                rng["$lt"] = until
            clauses.append({"created_at": rng})
        if statuses:
            clauses.append({"$or": statuses})
        if screen_id is not None:
            clauses.append({"screen_id": screen_id})
        if screen_ids is not None:
            clauses.append({"screen_id": {"$in": list(screen_ids)}})
        if exclude:
            clauses.append(exclude)
        query = {"$and": clauses}
        return run_page(self.col, query, ("created_at", DESCENDING), page, page_size, cap,
                        {"history": 0}, stream)

    # ---- ID lookups (indexed, every year) ----
    def id_query(self, q: str, screen_ids: List) -> Optional[Dict]:
        """Query for records whose ticket number or an ID field equals or starts with q,
        or None when nothing matches. Uses the "keys" index, so it is fast at any size."""
        key = norm_key(q)
        if len(key) < 2:
            return None
        query = {"keys": {"$regex": "^" + re.escape(key)}, "deleted": {"$ne": True},
                 "screen_id": {"$in": list(screen_ids)}}
        return query if self.col.find_one(query, {"_id": 1}) else None

    # ---- global search ----
    def global_search(self, screens: List[dict], q: str, page: int = 1,
                      page_size: Optional[int] = PAGE_SIZE, since: Optional[datetime] = None,
                      cap: Optional[int] = None, exclude: Optional[Dict] = None) -> Tuple[List[dict], int]:
        """Records in any screen whose ticket number or ID field equals or starts with q (every
        year, indexed); otherwise whose text, option label, owner, creator or comment contains
        q, created since `since`. self.mode tells which: "id" or "text"."""
        q = (q or "").strip()
        self.mode = ""
        if not q:
            return [], 0
        idq = self.id_query(q, [sc["_id"] for sc in screens])
        if idq:
            self.mode = "id"
            if exclude:
                idq["$and"] = [exclude]
            return run_page(self.col, idq, ("created_at", DESCENDING), page, page_size, cap,
                            {"history": 0})
        self.mode = "text"
        pattern = {"$regex": re.escape(q), "$options": "i"}
        ors: List[Dict] = [{"number": pattern}, {"owner": pattern}, {"created_by": pattern},
                           {"comments.text": pattern}]
        keys = set()
        for screen in screens:
            for f in ScreenRepository.fields(screen, include_archived=True):
                if f["control"] in OPTION_CONTROLS:
                    hits = [o["value"] for o in f.get("options", []) if q.lower() in o["label"].lower()]
                    if hits:
                        ors.append({"screen_id": screen["_id"], "data.%s" % f["key"]: {"$in": hits}})
                elif f["control"] == "file":
                    ors.append({"data.%s.stored_name" % f["key"]: pattern})
                elif f["control"] == "user":
                    hits = [u for u, d in user_directory().items()
                            if q.lower() in u.lower() or q.lower() in d["name"].lower()]
                    if hits:
                        ors.append({"data.%s" % f["key"]: {"$in": hits}})
                elif f["control"] == "table":
                    for c in f.get("columns", []):
                        if c["data_type"] == "string" and c["control"] not in OPTION_CONTROLS:
                            ors.append({"data.%s.%s" % (f["key"], c["key"]): pattern})
                elif f["data_type"] == "string" or f["control"] == "auto_number":
                    keys.add(f["key"])
        ors.extend({"data.%s" % k: pattern} for k in sorted(keys))
        query = {"deleted": {"$ne": True}, "$or": ors,
                 "screen_id": {"$in": [sc["_id"] for sc in screens]}}
        if since is not None:
            query["created_at"] = {"$gte": since}
        if exclude:
            query["$and"] = [exclude]
        return run_page(self.col, query, ("created_at", DESCENDING), page, page_size, cap,
                        {"history": 0})

    # ---- comments ----
    COMMENT_MAX = 5000

    def add_comment(self, screen: dict, record: dict, text: str, upload, user) -> Optional[dict]:
        """Append a comment (text and/or one file) to the record. Returns None when empty."""
        text = (text or "").strip()[:self.COMMENT_MAX]
        has_file = bool(upload and getattr(upload, "filename", ""))
        if not text and not has_file:
            return None
        now = utcnow()
        comment = {"id": new_id(), "at": now, "by": user.username,
                   "by_name": getattr(user, "display_name", user.username), "text": text}
        if has_file:
            folder = os.path.join(self.upload_root, screen["slug"], str(record["_id"]), "comments")
            os.makedirs(folder, exist_ok=True)
            original = secure_filename(upload.filename) or "file"
            ext = os.path.splitext(original)[1].lower()[:11]
            stored = secure_filename("%s_Comment_%s%s" % (record.get("number") or "record",
                                                          now.strftime("%Y%m%d%H%M%S"), ext))
            path = os.path.join(folder, "%s__%s" % (comment["id"], stored))
            upload.stream.seek(0)
            sha = hashlib.sha256()
            with open(path, "wb") as out:
                for chunk in iter(lambda: upload.stream.read(65536), b""):
                    sha.update(chunk)
                    out.write(chunk)
            comment["file"] = {"original_name": original, "stored_name": stored,
                               "path": os.path.relpath(path, self.upload_root),
                               "size": os.path.getsize(path), "sha256": sha.hexdigest(),
                               "content_type": upload.mimetype}
        self.col.update_one({"_id": record["_id"]}, {
            "$push": {"comments": comment,
                      "history": {"at": now, "by": user.username, "action": "commented"}},
            "$set": {"updated_at": now, "updated_by": user.username}})
        record.setdefault("comments", []).append(comment)
        return comment

    def comment(self, record: dict, comment_id: str) -> Optional[dict]:
        return next((c for c in record.get("comments", []) if c.get("id") == comment_id), None)

    # ---- search ----
    def search(self, screen: dict, q: str = "", filters: Optional[Dict[str, str]] = None,
               page: int = 1, since: Optional[datetime] = None,
               until: Optional[datetime] = None, page_size: Optional[int] = PAGE_SIZE,
               cap: Optional[int] = None, stream: bool = False,
               exclude: Optional[Dict] = None) -> Tuple[List[dict], int]:
        """Matching records, newest first. exclude: an extra clause, e.g. hide_cancelled(). stream=True returns (cursor, count) of every match.

        A q that equals or starts a ticket number / ID value finds those records in every
        year (indexed) and ignores since/until; self.mode is then "id", else "text"."""
        self.mode = ""
        query: Dict = {"screen_id": screen["_id"], "deleted": {"$ne": True}}
        q = (q or "").strip()
        idq = self.id_query(q, [screen["_id"]]) if q else None
        if idq:
            self.mode = "id"
            clauses = [{"data.%s" % k: v} for k, v in (filters or {}).items() if v]
            if exclude:
                clauses.append(exclude)
            if clauses:
                idq["$and"] = clauses
            return run_page(self.col, idq, ("created_at", DESCENDING), page, page_size, cap,
                            {"history": 0}, stream)
        if q:
            self.mode = "text"
        if since is not None or until is not None:
            query["created_at"] = {}
            if since is not None:
                query["created_at"]["$gte"] = since
            if until is not None:
                query["created_at"]["$lt"] = until
        clauses = []
        if q:
            pattern = {"$regex": re.escape(q), "$options": "i"}
            ors = [{"number": pattern}]
            for f in ScreenRepository.fields(screen):
                if f.get("searchable") and f["data_type"] == "string" \
                        and f["control"] not in OPTION_CONTROLS:
                    ors.append({"data.%s" % f["key"]: pattern})
                if f.get("searchable") and f["control"] == "user":
                    hits = [u for u, d in user_directory().items()
                            if q.lower() in u.lower() or q.lower() in d["name"].lower()]
                    if hits:
                        ors.append({"data.%s" % f["key"]: {"$in": hits}})
                if f.get("searchable") and f["control"] == "table":
                    for c in f.get("columns", []):
                        if c["data_type"] == "string" and c["control"] not in OPTION_CONTROLS:
                            ors.append({"data.%s.%s" % (f["key"], c["key"]): pattern})
                if f.get("searchable") and f["control"] in OPTION_CONTROLS:
                    hits = [o["value"] for o in f["options"] if q.lower() in o["label"].lower()]
                    if hits:
                        ors.append({"data.%s" % f["key"]: {"$in": hits}})
            clauses.append({"$or": ors})
        for key, value in (filters or {}).items():
            if value:
                clauses.append({"data.%s" % key: value})
        if exclude:
            clauses.append(exclude)
        if clauses:
            query["$and"] = clauses
        return run_page(self.col, query, ("created_at", DESCENDING), page, page_size, cap,
                        {"history": 0}, stream)


def unique_fields(screen: dict) -> List[dict]:
    """Active fields flagged as part of the screen's unique identifier."""
    return [f for f in ScreenRepository.fields(screen) if f.get("unique") and f["control"] in UNIQUE_CONTROLS]


def file_suffix(field: dict) -> str:
    """Short name used in stored file names: "RCA Document" -> RCA, "Incident Report" -> Report."""
    words = re.sub(r"[^A-Za-z0-9 ]+", " ", field["label"]).split()
    if not words:
        return field["key"]
    if words[0].isupper() and len(words[0]) > 1:
        return words[0]
    return words[-1].title() if len(words) > 1 else words[0].title()


def target_filename(number: Optional[str], field: dict, original: str) -> str:
    ext = os.path.splitext(original or "")[1].lower()[:11]
    return secure_filename("%s_%s%s" % (number or "record", file_suffix(field), ext))
