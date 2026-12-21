"""MongoDB connection management."""
import logging

from flask import Flask, current_app
from pymongo import ASCENDING, MongoClient
from pymongo.database import Database

log = logging.getLogger(__name__)


def _make_client(uri: str, timeout_ms: int):
    if uri.startswith("mongomock://"):
        import mongomock  # test-only dependency

        return mongomock.MongoClient()
    return MongoClient(uri, serverSelectionTimeoutMS=timeout_ms, tz_aware=True)


def init_db(app: Flask) -> None:
    cfg = app.config["PULSE"]["mongo"]
    client = _make_client(cfg["uri"], int(cfg["server_selection_timeout_ms"]))
    app.extensions["mongo_client"] = client
    app.extensions["mongo_db"] = client[cfg["db_name"]]
    ensure_indexes(app.extensions["mongo_db"])


def get_db() -> Database:
    return current_app.extensions["mongo_db"]


def ensure_indexes(db: Database) -> None:
    db.users.create_index([("username_lower", ASCENDING)], unique=True, name="uniq_username")
    db.users.create_index([("role", ASCENDING), ("active", ASCENDING)], name="role_active")

    from .audit import AuditRepository
    from .menus import MenuRepository
    from .records import RecordRepository
    from .screens import ScreenRepository

    MenuRepository.ensure_indexes(db)
    ScreenRepository.ensure_indexes(db)
    RecordRepository.ensure_indexes(db)
    AuditRepository.ensure_indexes(db)
    from .jobs import ensure_indexes as export_indexes

    export_indexes(db)
    from .bulk import BulkRepository

    BulkRepository.ensure_indexes(db)
    db.report_runs.create_index([("at", -1)], name="report_at")
    from .ticket_reports import ensure_indexes as tr_indexes

    tr_indexes(db)
    from .report_builder import ensure_indexes as rb_indexes

    rb_indexes(db)


def ping() -> bool:
    try:
        current_app.extensions["mongo_client"].admin.command("ping")
        return True
    except Exception as exc:  # pragma: no cover - depends on live server
        log.error("MongoDB ping failed: %s", exc)
        return False
