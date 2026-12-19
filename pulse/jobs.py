"""Excel exports: built straight away for up to BACKGROUND_DAYS, otherwise queued and built by
the background worker (`flask export-worker`, deploy/pulse-worker.service).

exports collection:
  {user_id, username, kind: list|audit|my, params, name, ticket_type, label,
   status: queued|running|ready|failed, rows, size, file, error,
   created_at, started_at, finished_at, expires_at (created + 7 days), seen}
Files live in storage.export_path; the worker deletes them, and their entries, when they expire.
"""
import logging
import os
import time
from datetime import timedelta
from itertools import islice
from typing import Dict, Optional

from pymongo import ASCENDING, DESCENDING, ReturnDocument

from . import timefmt
from .paging import BACKGROUND_DAYS, span_days
from .util import oid, utcnow

log = logging.getLogger(__name__)
RETENTION_DAYS = 7
STALE_MINUTES = 60  # a running job older than this was cut off (worker restart): run it again


def ensure_indexes(db) -> None:
    db.exports.create_index([("user_id", ASCENDING), ("created_at", DESCENDING)], name="user_created")
    db.exports.create_index([("status", ASCENDING), ("created_at", ASCENDING)], name="status_created")


def needs_background(since, until) -> bool:
    return since is not None and span_days(since, until) > BACKGROUND_DAYS


def export_dir(app) -> str:
    path = app.config["EXPORT_PATH"]
    os.makedirs(path, exist_ok=True)
    return path


# ---------------- building ----------------

def _hidden(db, user_doc):
    from .perms import hidden_screens
    from .users import User

    screens = [s["_id"] for s in db.screens.find({}, {"_id": 1})]
    return hidden_screens(User(user_doc), db, screens)


def build(db, kind: str, params: Dict, user_doc: dict, app_name: str, out=None):
    """Write the export for `params` (bytes, or into the file object `out`). Returns (data, rows)."""
    from .indexing import hide_cancelled, status_field
    from .records import RecordRepository
    from .screens import ScreenRepository

    name = user_doc.get("display_name") or user_doc["username"]
    if kind == "list":
        from .exports import records_xlsx

        screen = ScreenRepository(db).get(params["screen_id"])
        sf = status_field(screen)
        exclude = None if params.get("show_cancelled", True) or (sf and (params.get("filters") or {}).get(sf["key"])) \
            else hide_cancelled([screen])
        cursor, count = RecordRepository(db, "").search(
            screen, params.get("q", ""), params.get("filters") or {}, since=params.get("since"),
            until=params.get("until"), stream=True, exclude=exclude)
        return records_xlsx(screen, cursor, params["label"], name, app_name, count, out), count
    if kind == "audit":
        from .audit import AuditRepository, add_refs
        from .exports import audit_xlsx

        cursor, count = AuditRepository(db).search(
            None, None, params.get("q", ""), params.get("user", ""), params.get("action", ""),
            since=params.get("since"), until=params.get("until"),
            exclude_screens=list(_hidden(db, user_doc)), stream=True)

        def entries():
            while True:
                chunk = list(islice(cursor, 500))
                if not chunk:
                    return
                yield from add_refs(db, chunk)
        return audit_xlsx(entries(), params["label"], name, app_name, count, out), count
    if kind == "my":
        from .audit import record_title
        from .exports import owned_xlsx
        from .records import display_value

        screens = {s["_id"]: s for s in ScreenRepository(db).all()}
        hidden = _hidden(db, user_doc)
        visible = [sid for sid in screens if sid not in hidden]
        cursor, count = RecordRepository(db, "").owned(
            user_doc["username"], params.get("since"), params.get("until"), params.get("statuses"),
            params.get("screen_id"), screen_ids=visible, page_size=None, stream=True,
            exclude=None if params.get("show_cancelled", True) else hide_cancelled([screens[sid] for sid in visible]))

        def items():
            for r in cursor:
                sc = screens.get(r["screen_id"])
                if sc is None:
                    continue
                sf = status_field(sc)
                yield {"rec": r, "screen": sc, "title": record_title(sc, r),
                       "status": display_value(sf, r.get("data", {}).get(sf["key"])) if sf else ""}
        return owned_xlsx(items(), name, params["label"], app_name, count, out), count
    raise ValueError("Unknown export kind %r" % kind)


# ---------------- queue ----------------

def queue(db, user, kind: str, params: Dict, name: str, ticket_type: str) -> dict:
    now = utcnow()
    doc = {"user_id": user.doc["_id"], "username": user.username, "kind": kind, "params": params,
           "name": name, "ticket_type": ticket_type, "label": params.get("label", ""),
           "status": "queued", "created_at": now, "expires_at": now + timedelta(days=RETENTION_DAYS),
           "seen": False}
    doc["_id"] = db.exports.insert_one(doc).inserted_id
    return doc


def for_user(db, user_id) -> list:
    return list(db.exports.find({"user_id": user_id, "expires_at": {"$gt": utcnow()}})
                .sort("created_at", DESCENDING).limit(200))


def unseen_ready(db, user_id) -> int:
    return db.exports.count_documents({"user_id": user_id, "status": "ready", "seen": False,
                                       "expires_at": {"$gt": utcnow()}})


def get(db, user_id, export_id) -> Optional[dict]:
    _id = oid(export_id)
    return db.exports.find_one({"_id": _id, "user_id": user_id}) if _id else None


def delete(db, folder: str, job: dict) -> None:
    if job.get("file"):
        try:
            os.remove(os.path.join(folder, job["file"]))
        except OSError:
            pass
    db.exports.delete_one({"_id": job["_id"]})


def file_name(job: dict) -> str:
    stamp = timefmt.to_local(job["created_at"]).strftime("%Y%m%d_%H%M")
    base = "".join(ch if ch.isalnum() else "_" for ch in job["name"]).strip("_")[:60] or "export"
    return "%s_%s.xlsx" % (base, stamp)


# ---------------- worker ----------------

def claim(db) -> Optional[dict]:
    now = utcnow()
    db.exports.update_many({"status": "running", "started_at": {"$lt": now - timedelta(minutes=STALE_MINUTES)}},
                           {"$set": {"status": "queued"}})
    return db.exports.find_one_and_update(
        {"status": "queued", "expires_at": {"$gt": now}},
        {"$set": {"status": "running", "started_at": now}},
        sort=[("created_at", ASCENDING)], return_document=ReturnDocument.AFTER)


def run(db, folder: str, job: dict, app_name: str) -> None:
    user_doc = db.users.find_one({"_id": job["user_id"]})
    path = os.path.join(folder, "%s.xlsx" % job["_id"])
    try:
        if user_doc is None or not user_doc.get("active", True):
            raise ValueError("The account that asked for this export is no longer active.")
        with open(path + ".part", "wb") as out:
            _, rows = build(db, job["kind"], job["params"], user_doc, app_name, out)
        os.replace(path + ".part", path)
        db.exports.update_one({"_id": job["_id"]}, {"$set": {
            "status": "ready", "rows": rows, "size": os.path.getsize(path),
            "file": os.path.basename(path), "finished_at": utcnow()}})
    except Exception as exc:  # noqa: BLE001 - recorded on the job for the user to see
        log.exception("Export %s failed", job["_id"])
        if os.path.exists(path + ".part"):
            os.remove(path + ".part")
        db.exports.update_one({"_id": job["_id"]}, {"$set": {
            "status": "failed", "error": str(exc)[:300], "finished_at": utcnow()}})


def cleanup(db, folder: str) -> int:
    """Delete expired exports and their files, and files no entry points to."""
    gone = 0
    for job in db.exports.find({"expires_at": {"$lte": utcnow()}}):
        delete(db, folder, job)
        gone += 1
    known = {j.get("file") for j in db.exports.find({"file": {"$exists": True}}, {"file": 1})}
    cutoff = time.time() - 3600
    for fname in os.listdir(folder):
        full = os.path.join(folder, fname)
        if fname not in known and os.path.isfile(full) and os.path.getmtime(full) < cutoff:
            os.remove(full)
            gone += 1
    return gone


HEARTBEAT_ID = "export_worker"
HEARTBEAT_SECONDS = 120


def beat(db) -> None:
    db.settings.update_one({"_id": HEARTBEAT_ID}, {"$set": {"at": utcnow(), "pid": os.getpid()}}, upsert=True)


def worker_alive(db) -> bool:
    """True when the export-worker service has checked in during the last two minutes."""
    doc = db.settings.find_one({"_id": HEARTBEAT_ID}) or {}
    at = doc.get("at")
    if at is None:
        return False
    if at.tzinfo is None:
        from datetime import timezone

        at = at.replace(tzinfo=timezone.utc)
    return (utcnow() - at).total_seconds() < HEARTBEAT_SECONDS


def run_in_background(app) -> None:
    """Fallback when the worker service is not running: drain the queue in a thread of the web
    process, so the export still completes. Jobs are claimed atomically, so a worker that
    starts meanwhile never builds the same export twice."""
    import threading

    threading.Thread(target=work, args=(app,), kwargs={"once": True, "service": False},
                     daemon=True, name="pulse-export").start()


def work(app, once: bool = False, idle_seconds: float = 3.0, service: bool = True) -> int:
    """Run queued exports one at a time. once=True drains the queue and returns. service=True
    (the export-worker command) records a heartbeat so the portal knows a worker is running."""
    from .db import get_db

    done = 0
    last_cleanup = 0.0
    last_report = 0.0
    name = app.config["PULSE"]["app"]["name"]
    while True:
        with app.app_context():
            db = get_db()
            folder = export_dir(app)
            if service:
                beat(db)
            if time.time() - last_cleanup > 60:
                try:
                    cleanup(db, folder)
                except OSError:
                    log.exception("Export cleanup failed")
                last_cleanup = time.time()
            if service and time.time() - last_report > 20:
                last_report = time.time()
                try:
                    from .scheduled_reports import tick

                    tick(app)
                except Exception:
                    log.exception("Scheduled report failed")
            job = claim(db)
            if job:
                log.info("Export %s (%s) started", job["_id"], job["name"])
                run(db, folder, job, name)
                done += 1
                continue
        if once:
            return done
        time.sleep(idle_seconds)
