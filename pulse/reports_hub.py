"""📰 Reports (user menu): every generated report in one list.

Sources: scheduled daily reports (db.report_runs), report builder reports (db.rb_reports) and
ticket reports (db.ticket_reports). One table, newest first, with a search box, source chips,
ticket type and status filters and a date range that is always applied (From and To are
required; the default is the last 30 days in GST, at most one year).

People see only the sources their role can open (Tool access by role): scheduled reports with
feature "reports", report builder reports with "report_builder" or "reports", ticket reports
with "ticket_reports". Nothing here knows a ticket type by name: the ticket-type filter lists the
parent menus that exist.
"""
import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Dict, List, Optional

from . import features
from . import timefmt

SOURCES = [("scheduled", "🕘 Scheduled"), ("ticket", "📝 Ticket reports"), ("builder", "🧾 Report builder")]
SOURCE_FEATURE = {"scheduled": ("reports",), "builder": ("report_builder", "reports"), "ticket": ("ticket_reports",)}
STATES = [("complete", "Complete / sent"), ("draft", "Draft")]
DEFAULT_DAYS = 30
MAX_DAYS = 366
PAGE = 50


class HubError(ValueError):
    pass


def sources_for(user, db) -> List[str]:
    return [k for k, _ in SOURCES if any(features.allowed(user, db, f) for f in SOURCE_FEATURE[k])]


def date_range(date_from: str, date_to: str, today: Optional[date] = None):
    """(from, to, since UTC, until UTC, error). Both dates required; blank = last 30 days."""
    today = today or timefmt.now_local().date()
    err = ""
    try:
        d_to = date.fromisoformat(date_to) if date_to else today
        d_from = date.fromisoformat(date_from) if date_from else d_to - timedelta(days=DEFAULT_DAYS - 1)
    except ValueError:
        d_to, d_from, err = today, today - timedelta(days=DEFAULT_DAYS - 1), "Dates must look like 2026-12-20."
    if d_from > d_to:
        d_from, d_to, err = d_to, d_from, "From was after To, so the dates were swapped."
    if (d_to - d_from).days >= MAX_DAYS:
        d_from, err = d_to - timedelta(days=MAX_DAYS - 1), "The range can be one year at most; From was moved."
    since = timefmt.local_day_start_utc(datetime.combine(d_from, time.min))
    until = timefmt.local_day_start_utc(datetime.combine(d_to + timedelta(days=1), time.min))
    return d_from, d_to, since, until, err


def ticket_types(db) -> List[dict]:
    """Parent menus that open at least one screen, A to Z."""
    from .ticket_reports import ticket_types as tt

    return sorted(tt(db), key=lambda m: (m.get("name") or "").lower())


def _rx(q: str):
    return re.compile(re.escape(q.strip()), re.I) if q and q.strip() else None


def _aware(v):
    return v.replace(tzinfo=timezone.utc) if isinstance(v, datetime) and v.tzinfo is None else v


def collect(db, user, q: str = "", source: str = "", parent_id: str = "", state: str = "",
            since: Optional[datetime] = None, until: Optional[datetime] = None) -> Dict:
    """{rows (newest first), counts {source: n}, allowed [sources]}. Counts ignore the source chip."""
    from flask import url_for

    from .users import UserRepository

    allowed = sources_for(user, db)
    rx = _rx(q)
    window = {"$gte": since, "$lt": until}
    names = {u["username"]: u.get("display_name") or u["username"] for u in UserRepository(db).col.find({}, {"username": 1, "display_name": 1})}
    rows: List[Dict] = []
    who = [u for u, n in names.items() if rx and (rx.search(n) or rx.search(u))]

    def _or(fields, by_key):
        return [{f: rx} for f in fields] + ([{by_key: {"$in": who}}] if who else [])

    if "scheduled" in allowed and not parent_id:
        query: Dict = {"at": window}
        if rx:
            query["$or"] = _or(["subject", "label"], "by")
        if state == "draft":
            query["_id"] = None
        for r in db.report_runs.find(query, {"html": 0}).sort("at", -1).limit(1000):
            n = len(r.get("recipients") or [])
            rows.append({"source": "scheduled", "title": r.get("subject") or "Daily update",
                         "sub": ("Sent to %d %s" % (n, "person" if n == 1 else "people")) if r.get("status") == "sent"
                         else (r.get("error") or r.get("status", "").capitalize()),
                         "type": "All", "period": r.get("label", ""), "state": "complete",
                         "state_label": {"sent": "Sent", "stored": "Stored", "failed": "Failed", "not sent": "Not sent"}.get(r.get("status"), "Stored"),
                         "warn": r.get("status") in ("failed", "not sent"),
                         "at": _aware(r.get("at")), "by": names.get(r.get("by"), r.get("by") or "System"),
                         "open": url_for("main.report_view", run_id=r["_id"]), "pdf": "", "word": ""})

    if "builder" in allowed:
        from .report_builder import child_progress

        query = {"layout": {"$ne": True}, "updated_at": window}
        if rx:
            query["$or"] = _or(["title", "ref", "period.label"], "updated_by")
        if state in ("draft", "complete"):
            query["state"] = state
        if parent_id:
            query["children.%s" % parent_id] = {"$exists": True}
        can_build = features.allowed(user, db, "report_builder")
        for r in db.rb_reports.find(query).sort("updated_at", -1).limit(1000):
            pg = child_progress(db, r)
            done = r.get("state") == "complete"
            rows.append({"source": "builder", "title": r.get("title", ""),
                         "sub": "%s · %d of %d ticket types complete" % (r.get("ref", ""), pg["complete"], pg["total"]),
                         "type": "All", "period": (r.get("period") or {}).get("label", ""),
                         "state": "complete" if done else "draft",
                         "state_label": "Complete" if done else "Draft", "warn": False,
                         "at": _aware(r.get("updated_at")), "by": names.get(r.get("updated_by"), r.get("updated_by") or ""),
                         "open": url_for("tools.rb_report" if can_build else "tools.rb_view", report_id=r["_id"]),
                         "pdf": url_for("tools.rb_pdf", report_id=r["_id"]), "word": ""})

    if "ticket" in allowed:
        from . import ticket_reports as tr

        query = {"updated_at": window}
        if rx:
            from .indexing import norm_key

            hits = [str(x["_id"]) for x in db.records.find({"keys": norm_key(q)}, {"_id": 1}).limit(50)]
            query["$or"] = _or(["number", "title", "parent_name"], "updated_by") + \
                ([{"record_id": {"$in": hits}}] if hits else [])
        if state in ("draft", "complete"):
            query["state"] = state
        if parent_id:
            query["parent_id"] = parent_id
        for r in db.ticket_reports.find(query).sort("updated_at", -1).limit(1000):
            pg = tr.progress(r)
            done = r.get("state") == "complete"
            rows.append({"source": "ticket", "title": r.get("title") or r.get("number", ""),
                         "sub": "%d of %d sections complete" % (pg["complete"], pg["total"]),
                         "type": r.get("parent_name", ""), "period": r.get("number", ""),
                         "state": "complete" if done else "draft",
                         "state_label": "Complete" if done else "Draft", "warn": False,
                         "at": _aware(r.get("updated_at")), "by": names.get(r.get("updated_by"), r.get("updated_by") or ""),
                         "open": url_for("tools.tr_report", report_id=r["_id"]),
                         "pdf": url_for("tools.tr_download", report_id=r["_id"], kind="pdf", style="pulse"),
                         "word": url_for("tools.tr_download", report_id=r["_id"], kind="docx", style="pulse")})

    counts = {k: sum(1 for r in rows if r["source"] == k) for k in allowed}
    shown = [r for r in rows if not source or r["source"] == source]
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    shown.sort(key=lambda r: r["at"] or epoch, reverse=True)
    return {"rows": shown, "counts": counts, "total": sum(counts.values()), "allowed": allowed}
