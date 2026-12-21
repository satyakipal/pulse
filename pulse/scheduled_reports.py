"""Scheduled reports. The first is Daily reporting: a stand-up summary of what happened in a
time window, per ticket type (parent menu), emailed to chosen people and kept in the portal.

Settings live in db.settings {_id: "report_daily"}; every run is kept in db.report_runs.
The export worker (flask export-worker) calls tick() every few seconds: a run starts only when
the report is enabled, today is a chosen day and the run time has passed. A slot is claimed
atomically, so two processes never send the same report twice.
"""
import logging
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from . import timefmt
from .indexing import status_field, status_group
from .screens import ScreenRepository
from .util import utcnow

log = logging.getLogger(__name__)

SETTINGS_ID = "report_daily"
KEEP_DAYS = 90          # runs kept for the Reports page
LATE_HOURS = 6          # a run missed by more than this (server down) is skipped, not sent late
WINDOWS = [("prev_day", "Previous calendar day (00:00 – 23:59)"), ("24h", "Last 24 hours"),
           ("12h", "Last 12 hours (half a day)"), ("custom", "Last N hours")]
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
PRIORITY_RX = re.compile(r"priority|severity", re.I)
GROUP_RX = re.compile(r"entity|assigned by|components? affected|release type|issue category|channel", re.I)
NAME_RX = re.compile(r"entity name", re.I)
REOPEN_RX = re.compile(r"re-?open", re.I)
LIST_LIMIT = 15

DEFAULTS = {"enabled": False, "run_at": "07:00", "days": [0, 1, 2, 3, 4, 5, 6], "window": "prev_day",
            "hours": 24, "recipients": [], "extra": [], "sections": None}


class ReportError(ValueError):
    pass


# ------------------------------------------------------------------ settings
def settings(db) -> Dict:
    doc = db.settings.find_one({"_id": SETTINGS_ID}) or {}
    out = dict(DEFAULTS)
    out.update({k: v for k, v in doc.items() if k != "_id"})
    return out


def section_choices(db) -> List[Tuple[str, str]]:
    """[(key, label)]: the summary, the people table, then one per ticket type."""
    from .menus import MenuRepository

    out = [("summary", "All tracks at a glance"), ("people", "Who worked (all tracks)")]
    for p in MenuRepository(db).parents():
        if p.get("active", True) and _screens_of(db, p["_id"]):
            out.append(("track:%s" % p["_id"], ("%s %s" % (p.get("emoji") or "", p["name"])).strip()))
    return out


def chosen_sections(db, cfg: Dict) -> List[str]:
    keys = [k for k, _ in section_choices(db)]
    picked = cfg.get("sections")
    return keys if picked is None else [k for k in keys if k in picked]


def save(db, form, by: str) -> Dict:
    from .users import UserError, clean_email

    run_at = (form.get("run_at") or "").strip()
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", run_at):
        raise ReportError("Pick a run time like 07:00.")
    days = sorted({int(d) for d in form.getlist("days") if d.isdigit() and int(d) < 7})
    if not days:
        raise ReportError("Pick at least one day to run on.")
    window = form.get("window") or "prev_day"
    if window not in dict(WINDOWS):
        raise ReportError("Pick a time range.")
    try:
        hours = int(form.get("hours") or 24)
    except ValueError:
        raise ReportError("Hours must be a whole number.")
    if window == "custom" and not 1 <= hours <= 168:
        raise ReportError("Hours must be between 1 and 168 (one week).")
    people = {u["username"] for u in db.users.find({"active": True, "email": {"$nin": [None, ""]}}, {"username": 1})}
    recipients = [u for u in dict.fromkeys(form.getlist("recipients")) if u in people]
    extra = []
    for raw in re.split(r"[\s,;]+", form.get("extra") or ""):
        if raw:
            try:
                extra.append(clean_email(raw))
            except UserError:
                raise ReportError("%s is not a valid email address." % raw)
    keys = [k for k, _ in section_choices(db)]
    sections = [k for k in form.getlist("sections") if k in keys]
    if not sections:
        raise ReportError("Pick at least one section to include.")
    doc = {"run_at": run_at, "days": days, "window": window, "hours": hours,
           "recipients": recipients, "extra": list(dict.fromkeys(extra))[:50], "sections": sections,
           "updated_by": by, "updated_at": utcnow()}
    db.settings.update_one({"_id": SETTINGS_ID}, {"$set": doc}, upsert=True)
    return settings(db)


def set_enabled(db, on: bool, by: str) -> None:
    db.settings.update_one({"_id": SETTINGS_ID}, {"$set": {"enabled": bool(on), "updated_by": by,
                                                          "updated_at": utcnow()}}, upsert=True)


# ------------------------------------------------------------------ time
def window_for(cfg: Dict, at: datetime) -> Tuple[datetime, datetime, str]:
    """(since, until, label) in UTC for a run at `at` (aware)."""
    local = timefmt.to_local(at)
    if cfg.get("window", "prev_day") == "prev_day":
        day = (local - timedelta(days=1)).replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)
        since = timefmt.local_day_start_utc(day)
        return since, since + timedelta(days=1), day.strftime("%A %d %B %Y")
    hours = {"24h": 24, "12h": 12}.get(cfg.get("window"), int(cfg.get("hours") or 24))
    until = at.astimezone(timezone.utc)
    since = until - timedelta(hours=hours)
    f = "%d %b %Y, %I:%M %p"
    return since, until, "%s – %s" % (timefmt.to_local(since).strftime(f), timefmt.to_local(until).strftime(f))


def due_slot(cfg: Dict, now: datetime) -> Optional[str]:
    """Today's run slot ("YYYY-MM-DD HH:MM" in portal time) if it is due now, else None."""
    if not cfg.get("enabled"):
        return None
    local = timefmt.to_local(now)
    if local.weekday() not in (cfg.get("days") or []):
        return None
    hh, mm = (int(x) for x in cfg.get("run_at", "07:00").split(":"))
    slot = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if not slot <= local < slot + timedelta(hours=LATE_HOURS):
        return None
    key = slot.strftime("%Y-%m-%d %H:%M")
    return None if cfg.get("last_slot") == key else key


def next_run(cfg: Dict, now: datetime) -> Optional[datetime]:
    if not cfg.get("enabled") or not cfg.get("days"):
        return None
    local = timefmt.to_local(now)
    hh, mm = (int(x) for x in cfg.get("run_at", "07:00").split(":"))
    for add in range(0, 8):
        cand = (local + timedelta(days=add)).replace(hour=hh, minute=mm, second=0, microsecond=0)
        if cand.weekday() in cfg["days"] and cand > local and cfg.get("last_slot") != cand.strftime("%Y-%m-%d %H:%M"):
            return cand
    return None


# ------------------------------------------------------------------ data
def _screens_of(db, parent_id) -> List:
    out = []
    for m in db.menus.find({"parent_id": parent_id, "screen_id": {"$ne": None}}).sort("order", 1):
        if m["screen_id"] not in out:
            out.append(m["screen_id"])
    return out


def _labels(field: Optional[dict]) -> Dict:
    return {o["value"]: o["label"] for o in (field or {}).get("options", [])}


def _vals(value) -> List:
    if value in (None, "", []):
        return []
    return value if isinstance(value, list) else [value]


def _group_fields(screen: dict) -> List[Tuple[dict, Optional[dict]]]:
    """[(group field, nested "entity name" field or None)] for the grouped tables."""
    fields = [f for f in ScreenRepository.fields(screen)
              if f["control"] in ("dropdown", "radio", "multidropdown", "multiselect") and f.get("options")]
    from . import roles

    chosen = {f.get("role"): f for f in fields if f.get("role")}
    skip = {k: f["key"] for k, f in chosen.items() if k in ("status", "priority")}
    names = [chosen["name"]] if "name" in chosen else \
        [f for f in fields if not f.get("role") and NAME_RX.search(f["label"])]
    ent = roles.field(screen, "entity", among=fields, allowed=("dropdown", "radio", "multidropdown", "multiselect"))
    out, used = [], set()
    for f in fields:
        if f in names or f["key"] in skip.values():
            continue
        by_role = f.get("role") in ("entity", "category", "ref_type")
        if not by_role and (f.get("role") or not GROUP_RX.search(f["label"]) or PRIORITY_RX.search(f["label"])
                            or STATUS_LABEL_RX.search(f["label"])):
            continue
        nested = None
        if ent is not None and f["key"] == ent["key"]:
            nested = next((n for n in names if n["key"] not in used), None)
            if nested:
                used.add(nested["key"])
        out.append((f, nested))
    for n in names:
        if n["key"] not in used:
            out.append((n, None))
    return out


STATUS_LABEL_RX = re.compile(r"\bstatus\b", re.I)


def track_data(db, parent: dict, since: datetime, until: datetime) -> Dict:
    sids = _screens_of(db, parent["_id"])
    screens = [s for s in (db.screens.find_one({"_id": sid}) for sid in sids) if s]
    screen = next((s for s in screens if status_field(s)), screens[0] if screens else None)
    out = {"parent": parent, "screen": screen, "active": False}
    if screen is None:
        return out
    sf = status_field(screen)
    labels = _labels(sf)
    from . import roles

    pf = roles.field(screen, "priority")
    plabels = _labels(pf)
    window = {"$gte": since, "$lt": until}
    base = {"screen_id": {"$in": sids}, "deleted": {"$ne": True}}
    created = list(db.records.find(dict(base, created_at=window)).sort("created_at", 1))
    audits = list(db.audit.find({"screen_id": {"$in": sids}, "at": window,
                                 "action": {"$in": ["created", "updated", "commented"]}}))
    out["open_n"] = db.records.count_documents(dict(base, sgroup={"$ne": "closed"}))
    if not created and not audits:
        return out
    out["active"] = True
    moved, transitions, closed_ids, reopened_ids = Counter(), Counter(), set(), set()
    people = defaultdict(Counter)
    for a in audits:
        who = a.get("user_name") or a.get("username")
        people[who][a["action"]] += 1
        for c in a.get("changes") or []:
            if sf and c.get("key") == sf["key"] and a["action"] == "updated":
                new = c.get("new") or ""
                moved[new] += 1
                transitions[(c.get("old") or "–", new)] += 1
                if status_group(new, sf) == "closed":
                    closed_ids.add(a["record_id"])
                    people[who]["resolved"] += 1
                if REOPEN_RX.search(new):
                    reopened_ids.add(a["record_id"])
    open_q = dict(base, sgroup={"$ne": "closed"})
    proj = {"data": 1, "number": 1, "sgroup": 1}
    open_recs = list(db.records.find(open_q, proj))
    now_counts = Counter(labels.get(r.get("data", {}).get(sf["key"]), "(no status)") for r in open_recs) if sf else Counter()
    out.update(sf=sf, pf=pf, created=created, created_n=len(created), open_n=len(open_recs),
               closed_n=len(closed_ids), reopened_n=len(reopened_ids), changes_n=sum(transitions.values()))
    # status movement
    if sf:
        rows = []
        for o in sf.get("options", []):
            lab = o["label"]
            closed = status_group(lab, sf) == "closed"
            n_moved = moved.get(lab, 0) + (sum(1 for r in created if r.get("data", {}).get(sf["key"]) == o["value"]))
            n_now = None if closed else now_counts.get(lab, 0)
            if n_moved or n_now:
                rows.append({"label": lab, "moved": n_moved, "now": n_now})
        out["status_rows"] = rows
        out["transitions"] = [{"old": k[0], "new": k[1], "n": n} for k, n in transitions.most_common(12)]
    # priority x status
    touched_ids = list(closed_ids | reopened_ids)
    touched = {r["_id"]: r for r in db.records.find({"_id": {"$in": touched_ids}}, proj)} if touched_ids else {}
    if pf and sf:
        open_cols = [o["label"] for o in sf.get("options", []) if status_group(o["label"], sf) != "closed"]
        grid = defaultdict(Counter)
        for r in open_recs:
            grid[plabels.get(r.get("data", {}).get(pf["key"]), "Not set")][labels.get(r.get("data", {}).get(sf["key"]), "")] += 1
        for rid in closed_ids:
            r = touched.get(rid)
            if r:
                grid[plabels.get(r.get("data", {}).get(pf["key"]), "Not set")]["__closed"] += 1
        for r in created:
            grid[plabels.get(r.get("data", {}).get(pf["key"]), "Not set")]["__created"] += 1
        cols = [c for c in open_cols if any(grid[p].get(c) for p in grid)]
        prow = []
        for p in [o["label"] for o in pf.get("options", [])] + ["Not set"]:
            if p in grid:
                prow.append({"label": p, "created": grid[p]["__created"], "cells": [grid[p].get(c, 0) for c in cols],
                             "closed": grid[p]["__closed"]})
        out["prio"] = {"cols": cols, "rows": prow}
    # grouped tables
    groups = []
    for gf, nf in _group_fields(screen):
        gl, nl = _labels(gf), _labels(nf)
        agg = defaultdict(lambda: {"created": 0, "closed": 0, "open": 0, "kids": defaultdict(lambda: {"created": 0, "closed": 0, "open": 0})})

        def add(rec, metric):
            d = rec.get("data", {})
            gvals = _vals(d.get(gf["key"])) or [None]
            nvals = (_vals(d.get(nf["key"])) or [None]) if nf else []
            for g in gvals:
                bucket = agg[gl.get(g, "Not set") if g is not None else "Not set"]
                bucket[metric] += 1
                for n in nvals:
                    bucket["kids"][nl.get(n, "Not set") if n is not None else "Not set"][metric] += 1
        for r in created:
            add(r, "created")
        for rid in closed_ids:
            if rid in touched:
                add(touched[rid], "closed")
        for r in open_recs:
            add(r, "open")
        rows = sorted(agg.items(), key=lambda kv: (-kv[1]["created"], -kv[1]["open"], kv[0]))
        if any(v["created"] or v["closed"] for _, v in rows):
            groups.append({"label": gf["label"], "name_label": nf["label"] if nf else "",
                           "rows": [{"label": k, **{m: v[m] for m in ("created", "closed", "open")},
                                     "kids": sorted(({"label": kk, **vv} for kk, vv in v["kids"].items()),
                                                    key=lambda x: (-x["created"], -x["open"], x["label"]))}
                                    for k, v in rows]})
    out["groups"] = groups
    # lists
    from .audit import record_title

    def item(r):
        d = r.get("data", {})
        return {"number": r.get("number"), "title": record_title(screen, r),
                "priority": plabels.get(d.get(pf["key"]), "") if pf else "",
                "status": labels.get(d.get(sf["key"]), "") if sf else "",
                "owner": r.get("owner") or r.get("created_by", "")}
    out["created_list"] = [item(r) for r in created[:LIST_LIMIT]]
    out["reopened_list"] = [item(touched[i]) for i in reopened_ids if i in touched][:LIST_LIMIT]
    out["people"] = sorted(({"name": k, "created": v["created"], "updated": v["updated"],
                             "resolved": v["resolved"], "comments": v["commented"]} for k, v in people.items()),
                           key=lambda x: (-(x["created"] + x["updated"] + x["comments"]), x["name"]))
    # upcoming dates (fields flagged "upcoming") in the next 24 hours after the window
    up = []
    for f in ScreenRepository.fields(screen):
        if f.get("upcoming"):
            for r in db.records.find(dict(base, **{"data." + f["key"]: {"$gte": until, "$lt": until + timedelta(hours=24)}})).limit(LIST_LIMIT):
                up.append(dict(item(r), when=r["data"][f["key"]], what=f["label"]))
    out["upcoming"] = sorted(up, key=lambda x: str(x["when"]))[:LIST_LIMIT]
    return out


def build(db, cfg: Dict, since: datetime, until: datetime, label: str, app_name: str = "Pulse",
          base_url: str = "") -> Dict:
    """Subject, HTML and text of the report for one window."""
    from flask import render_template

    from .menus import MenuRepository

    picked = chosen_sections(db, cfg)
    names = {u["username"]: u.get("display_name") or u["username"] for u in db.users.find({}, {"username": 1, "display_name": 1})}
    tracks = []
    for p in MenuRepository(db).parents():
        key = "track:%s" % p["_id"]
        if p.get("active", True) and (key in picked or "summary" in picked or "people" in picked):
            t = track_data(db, p, since, until)
            if t.get("screen") is not None:
                t["shown"] = key in picked
                for x in t.get("created_list", []) + t.get("reopened_list", []) + t.get("upcoming", []):
                    x["owner"] = names.get(x["owner"], x["owner"])
                tracks.append(t)
    people = defaultdict(Counter)
    for t in tracks:
        for row in t.get("people", []):
            for k in ("created", "updated", "resolved", "comments"):
                people[row["name"]][k] += row[k]
    people_rows = sorted(({"name": k, **v} for k, v in people.items()), key=lambda x: (-(x["created"] + x["updated"]), x["name"]))
    total = Counter()
    for t in tracks:
        for k in ("created_n", "closed_n", "reopened_n", "open_n"):
            total[k] += t.get(k, 0) or 0
    ctx = dict(label=label, tracks=tracks, people=people_rows, total=total, sections=picked,
               app_name=app_name, base_url=base_url.rstrip("/"), tz=timefmt.label(),
               sent_at=timefmt.now_local().strftime("%d %b %Y, %I:%M %p"),
               window_name=dict(WINDOWS).get(cfg.get("window"), ""), status_group=status_group,
               fmt=lambda d: timefmt.fmt(d, "%d %b %I:%M %p"))
    html = render_template("email/daily_report.html", **ctx)
    lines = ["%s daily update · %s" % (app_name, label), ""]
    for t in tracks:
        if t["shown"]:
            lines.append("%s: %s" % (t["parent"]["name"], ("%d created, %d resolved or closed, %d reopened, %d open now"
                                                          % (t.get("created_n", 0), t.get("closed_n", 0), t.get("reopened_n", 0), t.get("open_n", 0)))
                                     if t["active"] else "no activity in this period."))
    return {"subject": "%s daily update · %s" % (app_name, label), "html": html, "text": "\n".join(lines)}


# ------------------------------------------------------------------ running
def recipients(db, cfg: Dict) -> List[str]:
    emails = [u["email"] for u in db.users.find({"username": {"$in": cfg.get("recipients") or []}, "active": True},
                                                {"email": 1}) if u.get("email")]
    return list(dict.fromkeys(emails + list(cfg.get("extra") or [])))


def run(db, app_cfg: Dict, by: str = "schedule", at: Optional[datetime] = None, send: bool = True) -> dict:
    """Build the report for the window ending at `at` (default now), store it, email it."""
    from . import mailer

    at = at or utcnow()
    cfg = settings(db)
    since, until, label = window_for(cfg, at)
    app_name = (app_cfg.get("app") or {}).get("name") or "Pulse"
    msg = build(db, cfg, since, until, label, app_name, (app_cfg.get("mail") or {}).get("base_url") or "")
    to = recipients(db, cfg)
    doc = {"kind": "daily", "at": utcnow(), "since": since, "until": until, "label": label,
           "subject": msg["subject"], "html": msg["html"], "recipients": to, "by": by, "status": "stored", "error": ""}
    if send:
        if not to:
            doc.update(status="not sent", error="No recipients are chosen.")
        else:
            try:
                mailer.send(app_cfg, to, [], msg["subject"], msg["html"], msg["text"])
                doc["status"] = "sent"
            except mailer.MailError as exc:
                doc.update(status="failed", error=str(exc))
    doc["_id"] = db.report_runs.insert_one(doc).inserted_id
    db.settings.update_one({"_id": SETTINGS_ID}, {"$set": {"last_run_at": doc["at"], "last_status": doc["status"],
                                                          "last_error": doc["error"]}}, upsert=True)
    return doc


def tick(app) -> Optional[dict]:
    """Called by the worker loop: run the daily report when its slot is due and it is enabled."""
    from .db import get_db

    db = get_db()
    now = utcnow()
    cfg = settings(db)
    slot = due_slot(cfg, now)
    if slot is None:
        cleanup(db, now)
        return None
    claimed = db.settings.update_one({"_id": SETTINGS_ID, "enabled": True, "last_slot": {"$ne": slot}},
                                     {"$set": {"last_slot": slot}})
    if not claimed.modified_count:
        return None
    log.info("Daily report for slot %s started", slot)
    return run(db, app.config["PULSE"], by="schedule", at=now)


def cleanup(db, now: datetime) -> int:
    return db.report_runs.delete_many({"at": {"$lt": now - timedelta(days=KEEP_DAYS)}}).deleted_count


def runs(db, limit: int = 100) -> List[dict]:
    return list(db.report_runs.find({}, {"html": 0}).sort("at", -1).limit(limit))
