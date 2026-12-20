"""Values kept on each record so big collections stay fast to query.

* keys      upper-cased ticket number and ID-like text values (Ref ID, Reference Ticket Number,
            Associated Ticket Ref, Jira ID...). Indexed: an exact or "starts with" search on
            them is instant across every year.
* sgroup    status group of the record's Status value: open / progress / pending / closed.
* closed_at when the status last moved into the closed group (None while not closed).
* reopened_at when it last moved out of the closed group.

They are set on every save. After an upgrade, or when a Status option is renamed or a new
ID field added, `flask reindex-records` refreshes them for existing records.
"""
import re
from datetime import datetime
from typing import Dict, List, Optional

from .screens import ScreenRepository

CLOSED_RX = re.compile(r"clos|resolv|complet|cancel|live in prod|went live|on.?boarded|\bdone\b|reject", re.I)
PENDING_RX = re.compile(r"pend|hold|block|postpon|wait|defer", re.I)
PROGRESS_RX = re.compile(r"progress|monitor|\buat\b|approv|review|investigat|working|testing", re.I)
UAT_RX = re.compile(r"\buat\b", re.I)
STATUS_RX = re.compile(r"\bstatus\b", re.I)
# Text fields holding ticket / reference identifiers.
ID_RX = re.compile(r"\bref\b|reference|\bid\b|jira|ticket[\s_]*(no|number|ref|id)", re.I)
ID_EXCLUDE_RX = re.compile(r"\btype\b", re.I)
GROUPS = ("open", "progress", "pending", "closed")


def status_group(label: str, field: Optional[dict] = None) -> str:
    """open / progress / pending / closed for a Status option label. An option's "Counts as"
    (set on the field form) wins; otherwise the label decides."""
    if field is not None and label:
        for o in field.get("options", []):
            if o.get("label") == label and o.get("group"):
                return "closed" if o["group"] == "cancelled" else o["group"]
    if not label:
        return "open"
    if UAT_RX.search(label):
        return "progress"  # "UAT Complete" is a stage, not the end
    if CLOSED_RX.search(label):
        return "closed"
    if PENDING_RX.search(label):
        return "pending"
    if PROGRESS_RX.search(label):
        return "progress"
    return "open"


def status_field(screen: dict) -> Optional[dict]:
    """The screen's Status field: the one with role "status", else guessed from its label."""
    from .roles import field

    return field(screen, "status")


def is_cancelled(option: dict) -> bool:
    g = option.get("group")
    return g == "cancelled" if g else bool(CANCEL_RX.search(option.get("label", "")))


CANCEL_RX = re.compile(r"cancel", re.I)


def cancelled_values(screen: dict) -> List:
    """Stored values of the screen's Status options that mean cancelled."""
    sf = status_field(screen)
    return [o["value"] for o in (sf or {}).get("options", []) if is_cancelled(o)]


def hide_cancelled(screens: List[dict]) -> Optional[Dict]:
    """A query clause that leaves out cancelled records of these screens, or None if none of
    them has a cancelled status."""
    nor = []
    for sc in screens:
        values = cancelled_values(sc)
        if values:
            nor.append({"screen_id": sc["_id"], "data." + status_field(sc)["key"]: {"$in": values}})
    return {"$nor": nor} if nor else None


def status_label(field: Optional[dict], value) -> str:
    if field is None or value in (None, "", []):
        return ""
    for o in field.get("options", []):
        if o["value"] == value:
            return o["label"]
    return str(value)


def id_fields(screen: dict) -> List[dict]:
    """One-line text fields whose label or key reads like an identifier."""
    out = []
    for f in ScreenRepository.fields(screen, include_archived=True):
        if f.get("role") == "ref_id" and f["control"] == "text":
            out.append(f)
            continue
        if f["control"] != "text" or f.get("data_type") not in (None, "string"):
            continue
        name = "%s %s" % (f["label"], f["key"].replace("_", " "))
        if ID_RX.search(name) and not ID_EXCLUDE_RX.search(name):
            out.append(f)
    return out


def norm_key(value) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip().upper()[:120]


def id_keys(screen: dict, number: Optional[str], data: Dict) -> List[str]:
    keys = [norm_key(number)] if number else []
    for f in id_fields(screen):
        v = norm_key(data.get(f["key"]))
        if v and v not in keys:
            keys.append(v)
    return keys


def derived(screen: dict, number: Optional[str], data: Dict, before: Optional[dict],
            now: datetime) -> Dict:
    """Fields to $set on the record: keys, sgroup, closed_at, reopened_at."""
    sf = status_field(screen)
    group = status_group(status_label(sf, data.get(sf["key"])), sf) if sf else "open"
    out = {"keys": id_keys(screen, number, data), "sgroup": group}
    was = (before or {}).get("sgroup")
    if group == "closed":
        out["closed_at"] = before.get("closed_at") if before and was == "closed" and before.get("closed_at") else now
    else:
        out["closed_at"] = None
        if was == "closed":
            out["reopened_at"] = now
    return out


def sync_status_groups(db, screen: dict) -> int:
    """Re-group a screen's records after its Status options changed. Returns records changed."""
    sf = status_field(screen)
    changed = 0
    base = {"screen_id": screen["_id"]}
    if sf is None:
        return db.records.update_many(dict(base, sgroup={"$ne": "open"}),
                                      {"$set": {"sgroup": "open", "closed_at": None}}).modified_count
    key = "data.%s" % sf["key"]
    known = []
    for o in sf.get("options", []):
        g = status_group(o["label"], sf)
        known.append(o["value"])
        q = dict(base, **{key: o["value"], "sgroup": {"$ne": g}})
        if g == "closed":
            for r in db.records.find(q, {"updated_at": 1, "created_at": 1}):
                db.records.update_one({"_id": r["_id"]}, {"$set": {
                    "sgroup": "closed", "closed_at": r.get("updated_at") or r.get("created_at")}})
                changed += 1
        else:
            changed += db.records.update_many(q, {"$set": {"sgroup": g, "closed_at": None}}).modified_count
    changed += db.records.update_many(dict(base, **{key: {"$nin": known}, "sgroup": {"$ne": "open"}}),
                                      {"$set": {"sgroup": "open", "closed_at": None}}).modified_count
    return changed


def reindex_records(db, batch: int = 1000, echo=None) -> int:
    """Recompute keys / sgroup / closed_at on every record (after an upgrade or schema change)."""
    from pymongo import UpdateOne

    screens = {s["_id"]: s for s in db.screens.find()}
    done = 0
    ops = []

    def flush(batch_ops):
        try:
            db.records.bulk_write(batch_ops, ordered=False)
        except TypeError:  # mongomock (tests) with a newer pymongo: one by one
            for op in batch_ops:
                db.records.update_one(op._filter, op._doc)
    for r in db.records.find({}, {"screen_id": 1, "number": 1, "data": 1, "sgroup": 1,
                                  "closed_at": 1, "updated_at": 1, "created_at": 1}):
        s = screens.get(r["screen_id"])
        if s is None:
            continue
        d = derived(s, r.get("number"), r.get("data") or {}, r, r.get("updated_at") or r.get("created_at"))
        d.pop("reopened_at", None)
        ops.append(UpdateOne({"_id": r["_id"]}, {"$set": d}))
        if len(ops) >= batch:
            flush(ops)
            done += len(ops)
            ops = []
            if echo:
                echo("  %d records…" % done)
    if ops:
        flush(ops)
        done += len(ops)
    return done
