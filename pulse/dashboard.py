"""Landing dashboards: Overview, SP Onboarding and Entity tickets.

Everything is worked out from the screens the admin built, so new tracks, fields and
lookup values show up without code changes:

* status:  the screen's dropdown/radio field called "Status"; each option's label is put in
           a group (open / in progress / pending / closed) by its wording.
* busy:    the record owner; only active editors are shown.
* upcoming: every date or datetime field (and date columns of table fields) with a value
           in the coming days, on records that are not closed.
* overdue: not closed and a due-like date (expected, planned, go live, due, closure, end,
           next follow up...) already passed.
* entity:  a dropdown labelled like "Responsible Entity" or "Assigned Entity".

Date fields hold the wall-clock time typed in the portal time zone; created_at and audit
times are UTC.
"""
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from . import timefmt
from .records import display_value
from .screens import OPTION_CONTROLS, ScreenRepository

GROUPS = [("open", "Open", "#257de0"), ("progress", "In progress", "#6a4ce2"),
          ("pending", "Pending / On hold", "#f47230"), ("closed", "Closed", "#00b894")]
GROUP_LABEL = {k: label for k, label, _ in GROUPS}
GROUP_COLOR = {k: c for k, _, c in GROUPS}
# Categorical order for tracks (validated palette); tracks past the eighth are grey.
TRACK_COLORS = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
OTHER_COLOR = "#8a94a8"
HEAT = ["#f3f1ff", "#d9d2ff", "#b3a6ff", "#8b78fe", "#6a52f6", "#4434d4"]

CLOSED_RX = re.compile(r"clos|resolv|complet|cancel|live in prod|went live|\bdone\b|reject", re.I)
PENDING_RX = re.compile(r"pend|hold|block|postpon|wait|defer", re.I)
PROGRESS_RX = re.compile(r"progress|monitor|\buat\b|approv|review|investigat|working|testing", re.I)
REOPEN_RX = re.compile(r"re-?open", re.I)
STATUS_RX = re.compile(r"\bstatus\b", re.I)
DUE_RX = re.compile(r"expected|planned|planed|\bdue\b|go.?live|closure|\bend\b|endtime|deadline|target|next follow", re.I)
ENTITY_RX = re.compile(r"(responsible|assigned)[\s_]*entity", re.I)
PRIORITY_RX = re.compile(r"priority|severity", re.I)
GOLIVE_RX = re.compile(r"go.?live", re.I)
LIVE_RX = re.compile(r"\blive\b", re.I)
UAT_RX = re.compile(r"\buat\b", re.I)
NAME_RX = re.compile(r"provider name|\bname\b", re.I)
DATE_CONTROLS = ("date", "datetime")


def status_group(label: str) -> str:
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


# ---------------- periods ----------------

PERIODS = {"day": ("Daily", 1), "week": ("Weekly", 7), "month": ("Monthly", 30), "custom": ("Custom", None)}


def _span_label(start: datetime, end: datetime) -> str:
    """'11–17 Dec 2026' style label for local [start, end)."""
    last = end - timedelta(days=1)
    if start.date() == last.date():
        return start.strftime("%d %b %Y")
    if start.year != last.year:
        return "%s – %s" % (start.strftime("%d %b %Y"), last.strftime("%d %b %Y"))
    if start.month != last.month:
        return "%s – %s" % (start.strftime("%d %b"), last.strftime("%d %b %Y"))
    return "%s–%s" % (start.strftime("%d"), last.strftime("%d %b %Y"))


def period(args) -> Dict:
    """The selected time frame and the one before it (same length), in local and UTC."""
    kind = args.get("p") if args.get("p") in PERIODS else "week"
    today = timefmt.now_local().replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
    start = end = None
    error = ""
    if kind == "custom":
        try:
            start = datetime.strptime(args.get("from", ""), "%Y-%m-%d")
            end = datetime.strptime(args.get("to", ""), "%Y-%m-%d") + timedelta(days=1)
            if end <= start:
                raise ValueError
            if (end - start).days > 731:
                start = end - timedelta(days=731)
        except ValueError:
            error = "Pick a valid custom range; showing the last 7 days."
            kind, start, end = "week", None, None
    if start is None:
        days = PERIODS[kind][1]
        end = today + timedelta(days=1)
        start = end - timedelta(days=days)
    length = end - start
    prev_start, prev_end = start - length, start
    utc = lambda d: timefmt.local_day_start_utc(d)  # noqa: E731
    return {"kind": kind, "start": start, "end": end, "days": length.days,
            "start_utc": utc(start), "end_utc": utc(end),
            "prev_start_utc": utc(prev_start), "prev_end_utc": utc(prev_end),
            "label": _span_label(start, end), "prev_label": _span_label(prev_start, prev_end),
            "start_label": start.strftime("%d %b"),
            "from": start.strftime("%Y-%m-%d"), "to": (end - timedelta(days=1)).strftime("%Y-%m-%d"),
            "error": error}


def _aware(dt):
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _wall(value) -> Optional[datetime]:
    """A date field's value as a naive local wall-clock datetime."""
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value[:19]).replace(tzinfo=None)
        except ValueError:
            return None
    return None


# ---------------- schema helpers ----------------

def status_field(screen: dict) -> Optional[dict]:
    for f in ScreenRepository.fields(screen):
        if f["control"] in ("dropdown", "radio") and (f["key"] == "status" or STATUS_RX.search(f["label"])):
            return f
    return None


def find_field(screen: dict, pattern, controls=OPTION_CONTROLS + ("checkbox",)) -> Optional[dict]:
    for f in ScreenRepository.fields(screen):
        if f["control"] in controls and (pattern.search(f["label"]) or pattern.search(f["key"].replace("_", " "))):
            return f
    return None


def option_label(field: Optional[dict], value) -> str:
    if field is None or value in (None, "", []):
        return ""
    if isinstance(value, list):
        value = value[0] if value else ""
    for o in field.get("options", []):
        if o["value"] == value:
            return o["label"]
    return str(value)


def date_fields(screen: dict) -> List[dict]:
    """[{key, label, column(optional), due}] for every date/datetime field and table date column."""
    out = []
    for f in ScreenRepository.fields(screen):
        if f["control"] in DATE_CONTROLS:
            out.append({"key": f["key"], "label": f["label"], "column": None,
                        "due": bool(DUE_RX.search(f["label"]))})
        elif f["control"] == "table":
            for c in f.get("columns", []):
                if c.get("control") in DATE_CONTROLS:
                    out.append({"key": f["key"], "label": "%s (%s)" % (c["label"], f["label"]),
                                "column": c["key"], "due": bool(DUE_RX.search(c["label"]))})
    return out


def date_values(rec: dict, df: dict) -> List[datetime]:
    raw = rec.get("data", {}).get(df["key"])
    if df["column"] is None:
        v = _wall(raw)
        return [v] if v else []
    vals = []
    for row in raw if isinstance(raw, list) else []:
        if isinstance(row, dict):
            v = _wall(row.get(df["column"]))
            if v:
                vals.append(v)
    return vals


# ---------------- loading ----------------

class Data:
    """Tracks, screens and records the user may see, with each record's status group."""

    def __init__(self, db, user):
        from .perms import NONE, hidden_screens, menu_level

        self.db = db
        screens = ScreenRepository(db).all()
        hidden = hidden_screens(user, db, [s["_id"] for s in screens])
        self.screens = {s["_id"]: s for s in screens if s["_id"] not in hidden}
        menus = list(db.menus.find({"active": {"$ne": False}}).sort("order", 1))
        parents = [m for m in menus if m.get("parent_id") is None and menu_level(user, m["_id"]) != NONE]
        pid = {p["_id"] for p in parents}
        self.menu_parent = {m["_id"]: m["parent_id"] for m in menus if m.get("parent_id") in pid}
        screen_parent: Dict = {}
        for m in menus:
            if m.get("parent_id") in pid and m.get("screen_id") in self.screens:
                screen_parent.setdefault(m["screen_id"], m["parent_id"])
        self.tracks = []
        for i, p in enumerate(parents):
            self.tracks.append({"id": p["_id"], "name": p["name"], "emoji": p.get("emoji") or "•",
                                "acronym": p.get("acronym") or "", "slug": p.get("slug"),
                                "color": TRACK_COLORS[i] if i < len(TRACK_COLORS) else OTHER_COLOR})
        self.track_by_id = {t["id"]: t for t in self.tracks}
        self.status_fields = {sid: status_field(s) for sid, s in self.screens.items()}
        self.records = []
        for r in db.records.find({"screen_id": {"$in": list(self.screens)}, "deleted": {"$ne": True}},
                                 {"history": 0, "comments": 0}):
            track = self.menu_parent.get(r.get("menu_id")) or screen_parent.get(r["screen_id"])
            if track is None:
                continue  # not reachable through any menu this user can open
            sf = self.status_fields.get(r["screen_id"])
            r["status_label"] = option_label(sf, r.get("data", {}).get(sf["key"])) if sf else ""
            r["group"] = status_group(r["status_label"])
            r["track"] = track
            r["created_at"] = _aware(r.get("created_at"))
            self.records.append(r)
        self.by_id = {r["_id"]: r for r in self.records}
        self._closed_cache: Dict = {}

    # status changes from the audit trail
    def status_changes(self, since, until) -> List[dict]:
        """[(record, old_group, new_group, at)] for status changes logged in [since, until)."""
        key = (since, until)
        if key in self._closed_cache:
            return self._closed_cache[key]
        out = []
        q = {"at": {"$gte": since, "$lt": until}, "record_id": {"$in": list(self.by_id)},
             "action": {"$in": ["created", "updated"]}}
        for a in self.db.audit.find(q, {"record_id": 1, "changes": 1, "at": 1, "action": 1}):
            rec = self.by_id.get(a["record_id"])
            sf = self.status_fields.get(rec["screen_id"]) if rec else None
            if not sf:
                continue
            for c in a.get("changes") or []:
                if c.get("key") == sf["key"]:
                    out.append({"rec": rec, "old": c.get("old") or "", "new": c.get("new") or "",
                                "old_group": status_group(c.get("old") or "") if c.get("old") else None,
                                "new_group": status_group(c.get("new") or ""), "at": _aware(a["at"])})
        self._closed_cache[key] = out
        return out

    def closed_ids(self, since, until) -> set:
        return {c["rec"]["_id"] for c in self.status_changes(since, until)
                if c["new_group"] == "closed" and c["old_group"] != "closed"}

    def created_in(self, since, until, records=None) -> List[dict]:
        return [r for r in (self.records if records is None else records)
                if r["created_at"] and since <= r["created_at"] < until]

    def screen(self, rec):
        return self.screens[rec["screen_id"]]


def _editors(db) -> List[dict]:
    return sorted(db.users.find({"active": True, "role": "editor"}, {"username": 1, "display_name": 1}),
                  key=lambda u: (u.get("display_name") or u["username"]).lower())


def _delta(now: int, before: int) -> Dict:
    d = now - before
    return {"diff": d, "before": before, "arrow": "▲" if d > 0 else ("▼" if d < 0 else "="),
            "text": ("%+d" % d) if d else "no change"}


def _trend(data: Data, per: Dict) -> Dict:
    """Created vs closed per bucket: hours for one day, days up to 31, weeks up to 120, months."""
    start, end, days = per["start"], per["end"], per["days"]
    if days <= 1:
        step, fmt = timedelta(hours=3), "%H:%M"
    elif days <= 31:
        step, fmt = timedelta(days=1), "%d %b"
    elif days <= 120:
        step, fmt = timedelta(days=7), "%d %b"
    else:
        step, fmt = None, "%b %y"
    edges = []
    if step:
        t = start
        while t < end:
            edges.append(t)
            t += step
    else:
        t = start.replace(day=1)
        while t < end:
            edges.append(max(t, start))
            t = (t.replace(day=28) + timedelta(days=4)).replace(day=1)
    edges_utc = [timefmt.local_day_start_utc(e) for e in edges] + [per["end_utc"]]
    created = [0] * len(edges)
    closed = [0] * len(edges)

    def slot(at):
        for i in range(len(edges)):
            if edges_utc[i] <= at < edges_utc[i + 1]:
                return i
        return None

    for r in data.created_in(per["start_utc"], per["end_utc"]):
        i = slot(r["created_at"])
        if i is not None:
            created[i] += 1
    seen = set()
    for c in data.status_changes(per["start_utc"], per["end_utc"]):
        if c["new_group"] == "closed" and c["old_group"] != "closed" and c["rec"]["_id"] not in seen:
            seen.add(c["rec"]["_id"])
            i = slot(c["at"])
            if i is not None:
                closed[i] += 1
    return {"labels": [e.strftime(fmt) for e in edges], "created": created, "closed": closed,
            "max": max(created + closed + [1])}


def _upcoming(data: Data, now: datetime, days: int, limit: int = 40) -> List[dict]:
    until = now + timedelta(days=days)
    items = []
    for r in data.records:
        if r["group"] == "closed":
            continue
        screen = data.screen(r)
        for df in date_fields(screen):
            for v in date_values(r, df):
                if now <= v < until or (v.date() == now.date() and v.hour == 0 and v.minute == 0):
                    items.append({"when": v, "field": df["label"], "rec": r, "screen": screen,
                                  "track": data.track_by_id.get(r["track"])})
    items.sort(key=lambda x: x["when"])
    return items[:limit]


def _overdue(data: Data, rec: dict, today: datetime) -> Optional[int]:
    """Days the record is overdue (by its earliest passed due-like date), else None."""
    if rec["group"] == "closed":
        return None
    worst = None
    for df in date_fields(data.screen(rec)):
        if not df["due"]:
            continue
        for v in date_values(rec, df):
            if v < today:
                d = (today - v).days
                worst = d if worst is None else max(worst, d)
    return worst


def _title(screen, rec) -> str:
    from .audit import record_title

    return record_title(screen, rec) or rec.get("number") or ""


# ---------------- entity helpers ----------------

def entity_screens(data: Data) -> List[dict]:
    out = []
    for sid, s in data.screens.items():
        f = find_field(s, ENTITY_RX, controls=OPTION_CONTROLS)
        if f:
            out.append({"screen": s, "field": f, "priority": find_field(s, PRIORITY_RX, ("dropdown", "radio")),
                        "status": data.status_fields.get(sid)})
    return out


def entity_rows(data: Data, per: Dict, records_filter=None) -> Dict:
    """Entities (all lookup values, so new ones appear at once) with counts per status group:
    open groups as of now, closed = closed in the period."""
    es = entity_screens(data)
    names: List[str] = []
    for e in es:
        for o in e["field"].get("options", []):
            if o.get("active", True) and o["label"] not in names:
                names.append(o["label"])
    closed = data.closed_ids(per["start_utc"], per["end_utc"])
    rows = {n: Counter() for n in names}
    recs = []
    sids = {e["screen"]["_id"]: e for e in es}
    for r in data.records:
        e = sids.get(r["screen_id"])
        if not e:
            continue
        name = option_label(e["field"], r.get("data", {}).get(e["field"]["key"])) or "Not set"
        r["entity"] = name
        if records_filter and not records_filter(r, e):
            continue
        recs.append(r)
        if r["group"] != "closed":
            rows.setdefault(name, Counter())[r["group"]] += 1
        elif r["_id"] in closed:
            rows.setdefault(name, Counter())["closed"] += 1
    out = [{"name": n, "counts": [c.get(k, 0) for k, _, _ in GROUPS], "total": sum(c.values()),
            "open": sum(c.get(k, 0) for k in ("open", "progress", "pending"))} for n, c in rows.items()]
    out.sort(key=lambda x: (-x["open"], -x["total"], x["name"]))
    return {"rows": out, "max": max([x["total"] for x in out] + [1]), "screens": es, "records": recs}


def entity_insights(data: Data, per: Dict, ent: Dict, now_utc) -> List[Dict]:
    tips = []
    open_total = sum(r["open"] for r in ent["rows"])
    if open_total:
        top = ent["rows"][0]
        pend = top["counts"][2]
        tips.append({"icon": "⚠", "html": "<b>%s</b> holds %d of %d open entity issues (%d%%)%s." % (
            top["name"], top["open"], open_total, round(100.0 * top["open"] / open_total),
            (", %d pending or on hold" % pend) if pend else "")})
    stale = Counter()
    oldest = {}
    for r in ent["records"]:
        if r["group"] == "pending" and r["created_at"]:
            age = (now_utc - r["created_at"]).days
            if age > 7:
                stale[r["entity"]] += 1
                oldest[r["entity"]] = max(oldest.get(r["entity"], 0), age)
    if stale:
        name, n = stale.most_common(1)[0]
        tips.append({"icon": "⏱", "html": "<b>%d %s issue%s</b> pending more than 7 days (oldest %d days)." % (
            n, name, "" if n == 1 else "s", oldest[name])})
    closers = sorted(ent["rows"], key=lambda x: -x["counts"][3])
    if closers and closers[0]["counts"][3]:
        tips.append({"icon": "✓", "html": "<b>%s</b> had the most issues closed in %s: %d." % (
            closers[0]["name"], per["label"], closers[0]["counts"][3])})
    reopened = Counter()
    ids = {r["_id"] for r in ent["records"]}
    for c in data.status_changes(per["start_utc"], per["end_utc"]):
        if c["rec"]["_id"] in ids and (REOPEN_RX.search(c["new"]) or
                                       (c["old_group"] == "closed" and c["new_group"] != "closed")):
            reopened[c["rec"].get("entity", "")] += 1
    if reopened:
        total = sum(reopened.values())
        tips.append({"icon": "↻", "html": "<b>%d issue%s reopened</b> in %s, most for %s." % (
            total, "" if total == 1 else "s", per["label"], reopened.most_common(1)[0][0])})
    if not tips:
        tips.append({"icon": "✓", "html": "No open entity issues right now."})
    return tips


# ---------------- pages ----------------

def overview(db, user, args) -> Dict:
    per = period(args)
    data = Data(db, user)
    now_local = timefmt.now_local().replace(tzinfo=None)
    today = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    track_filter = args.get("track", "")
    if track_filter:
        data.records = [r for r in data.records if str(r["track"]) == track_filter]
        data.by_id = {r["_id"]: r for r in data.records}
    open_recs = [r for r in data.records if r["group"] != "closed"]
    created = len(data.created_in(per["start_utc"], per["end_utc"]))
    created_prev = len(data.created_in(per["prev_start_utc"], per["prev_end_utc"]))
    closed = len(data.closed_ids(per["start_utc"], per["end_utc"]))
    closed_prev = len(data.closed_ids(per["prev_start_utc"], per["prev_end_utc"]))
    open_start = len(open_recs) - created + closed
    overdue = {r["_id"]: d for r in open_recs for d in [_overdue(data, r, today)] if d is not None}
    upcoming = _upcoming(data, now_local, 7)
    editors = _editors(db)
    heat = []
    owned = defaultdict(list)
    for r in open_recs:
        owned[r.get("owner")].append(r)
    closed_ids = data.closed_ids(per["start_utc"], per["end_utc"])
    last = {}
    for a in db.audit.aggregate([{"$group": {"_id": "$username", "at": {"$max": "$at"}}}]):
        last[a["_id"]] = _aware(a["at"])
    hmax = 1
    for u in editors:
        mine = owned.get(u["username"], [])
        counts = Counter(r["track"] for r in mine)
        cells = [counts.get(t["id"], 0) for t in data.tracks]
        hmax = max([hmax] + cells)
        heat.append({"user": u, "cells": cells, "open": len(mine),
                     "overdue": sum(1 for r in mine if r["_id"] in overdue),
                     "closed": sum(1 for r in data.records if r["_id"] in closed_ids and r.get("owner") == u["username"]),
                     "last": last.get(u["username"])})
    for row in heat:
        row["levels"] = [0 if v == 0 else min(5, 1 + int(4 * v / hmax)) for v in row["cells"]]
    ent = entity_rows(data, per)
    return {"per": per, "tracks": data.tracks, "track_filter": track_filter,
            "track_opts": [("", "All tracks")] + [(str(t["id"]), t["name"]) for t in data.tracks],
            "kpi": {"open": len(open_recs), "open_d": _delta(len(open_recs), open_start),
                    "created": created, "created_d": _delta(created, created_prev),
                    "closed": closed, "closed_d": _delta(closed, closed_prev),
                    "overdue": len(overdue), "overdue_max": max(overdue.values()) if overdue else 0,
                    "due7": len(upcoming), "due_today": sum(1 for u in upcoming if u["when"].date() == today.date())},
            "heat": heat, "heat_colors": HEAT, "upcoming": upcoming[:20], "today": today, "trend": _trend(data, per),
            "entities": ent["rows"], "entity_max": ent["max"], "has_entities": bool(ent["screens"]),
            "insights": entity_insights(data, per, ent, datetime.now(timezone.utc)),
            "groups": GROUPS}


def sp_onboarding(db, user, args) -> Dict:
    per = period(args)
    data = Data(db, user)
    screen = next((s for s in data.screens.values() if find_field(s, GOLIVE_RX, DATE_CONTROLS)), None)
    out = {"per": per, "screen": screen, "groups": GROUPS}
    if screen is None:
        return out
    golive = find_field(screen, GOLIVE_RX, DATE_CONTROLS)
    sf = data.status_fields.get(screen["_id"])
    recs = [r for r in data.records if r["screen_id"] == screen["_id"]]
    mix_fields = [f for f in ScreenRepository.fields(screen)
                  if f["control"] in ("dropdown", "radio", "checkbox", "multiselect", "multidropdown")
                  and f is not sf and not re.search(r"\bref", f["label"], re.I)
                  and (f["control"] == "checkbox" or 1 < len(f.get("options", [])) <= 10)][:4]
    filters = {}
    for f in mix_fields:
        if f["control"] in ("dropdown", "radio") and args.get("f_" + f["key"]):
            filters[f["key"]] = args.get("f_" + f["key"])
    if filters:
        recs = [r for r in recs if all(r.get("data", {}).get(k) == v for k, v in filters.items())]

    def stage(r):
        lbl = r["status_label"]
        if lbl and LIVE_RX.search(lbl) and not PENDING_RX.search(lbl):
            return "live"
        if lbl and UAT_RX.search(lbl):
            return "uat"
        if r["group"] == "pending":
            return "hold"
        if r["group"] == "closed":
            return "closed"
        return "onboarding"

    for r in recs:
        r["stage"] = stage(r)
        r["golive"] = _wall(r.get("data", {}).get(golive["key"]))
    st = Counter(r["stage"] for r in recs)
    today = timefmt.now_local().replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
    went_live = {c["rec"]["_id"] for c in data.status_changes(per["start_utc"], per["end_utc"])
                 if LIVE_RX.search(c["new"]) and not LIVE_RX.search(c["old"] or "")}
    went_live_prev = {c["rec"]["_id"] for c in data.status_changes(per["prev_start_utc"], per["prev_end_utc"])
                      if LIVE_RX.search(c["new"]) and not LIVE_RX.search(c["old"] or "")}
    went_live &= {r["_id"] for r in recs}
    went_live_prev &= {r["_id"] for r in recs}
    upcoming = sorted([r for r in recs if r["stage"] != "live" and r["golive"] and today <= r["golive"] < today + timedelta(days=30)],
                      key=lambda r: r["golive"])
    # pipeline: every status option, in the admin's order, plus records with no status
    pipeline = []
    if sf:
        for o in sf.get("options", []):
            n = sum(1 for r in recs if r.get("data", {}).get(sf["key"]) == o["value"])
            if o.get("active", True) or n:
                pipeline.append({"label": o["label"], "count": n, "color": _stage_color(status_group(o["label"]), o["label"])})
    blank = sum(1 for r in recs if not r["status_label"])
    if blank:
        pipeline.insert(0, {"label": "No status yet", "count": blank, "color": GROUP_COLOR["open"]})
    pmax = max([p["count"] for p in pipeline] + [1])
    # go-lives by month: five months back to three ahead
    first = today.replace(day=1)
    months = []
    m = first
    for _ in range(5):
        m = (m - timedelta(days=1)).replace(day=1)
    for _ in range(9):
        nxt = (m.replace(day=28) + timedelta(days=4)).replace(day=1)
        live_n = sum(1 for r in recs if r["golive"] and m <= r["golive"] < nxt and r["stage"] == "live")
        plan_n = sum(1 for r in recs if r["golive"] and m <= r["golive"] < nxt and r["stage"] != "live")
        months.append({"label": m.strftime("%b %y"), "live": live_n, "planned": plan_n, "current": m == first})
        m = nxt
    mmax = max([x["live"] + x["planned"] for x in months] + [1])
    name_f = find_field(screen, NAME_RX, ("text",))
    table = sorted([r for r in recs if r["stage"] != "live"],
                   key=lambda r: (r["golive"] is None, r["golive"] or today))
    rows = []
    for r in table[:100]:
        rows.append({"rec": r, "name": (r.get("data", {}).get(name_f["key"]) if name_f else "") or _title(screen, r),
                     "golive": r["golive"], "days": (r["golive"] - today).days if r["golive"] else None,
                     "cells": [display_value(f, r.get("data", {}).get(f["key"])) for f in mix_fields
                               if f["control"] in ("dropdown", "radio")][:2]})
    mix = []
    for f in mix_fields:
        if f["control"] == "checkbox":
            yes = sum(1 for r in recs if r.get("data", {}).get(f["key"]))
            parts = [("Yes", yes), ("No", len(recs) - yes)]
        else:
            c = Counter()
            for r in recs:
                v = r.get("data", {}).get(f["key"])
                for item in (v if isinstance(v, list) else [v]):
                    if item not in (None, ""):
                        c[item] += 1
            parts = [(o["label"], c.get(o["value"], 0)) for o in f.get("options", []) if o.get("active", True) or c.get(o["value"])]
        mix.append({"label": f["label"], "parts": [{"label": l, "count": n, "color": TRACK_COLORS[i % 8]} for i, (l, n) in enumerate(parts)],
                    "total": sum(n for _, n in parts)})
    live = st.get("live", 0)
    return dict(out, sf=sf, golive=golive, recs=recs, filters=filters,
                filter_fields=[{"key": f["key"], "label": f["label"],
                                "opts": [("", "All " + f["label"].lower())] + [(o["value"], o["label"]) for o in f.get("options", [])]}
                               for f in mix_fields if f["control"] in ("dropdown", "radio")],
                kpi={"live": live, "live_d": _delta(len(went_live), len(went_live_prev)), "went_live": len(went_live),
                     "onboarding": st.get("onboarding", 0), "uat": st.get("uat", 0), "hold": st.get("hold", 0),
                     "upcoming": len(upcoming),
                     "upcoming_month": sum(1 for r in upcoming if r["golive"].month == today.month)},
                pipeline=pipeline, pmax=pmax, months=months, mmax=mmax, rows=rows,
                row_heads=[f["label"] for f in mix_fields if f["control"] in ("dropdown", "radio")][:2],
                mix=mix, today=today)


def _stage_color(group: str, label: str) -> str:
    if LIVE_RX.search(label) and group != "pending":
        return GROUP_COLOR["closed"]
    return GROUP_COLOR[group]


def entity_tickets(db, user, args) -> Dict:
    per = period(args)
    data = Data(db, user)
    es = entity_screens(data)
    f_entity = args.get("entity", "")
    f_group = args.get("group", "active")
    f_priority = args.get("priority", "")
    f_screen = args.get("screen", "")

    def keep(r, e):
        if f_screen and str(r["screen_id"]) != f_screen:
            return False
        if f_entity and r["entity"] != f_entity:
            return False
        if f_priority:
            pf = e["priority"]
            if not pf or option_label(pf, r.get("data", {}).get(pf["key"])) != f_priority:
                return False
        return True

    ent = entity_rows(data, per, keep)
    recs = ent["records"]
    closed_now = data.closed_ids(per["start_utc"], per["end_utc"])
    closed_prev = data.closed_ids(per["prev_start_utc"], per["prev_end_utc"])
    ids = {r["_id"] for r in recs}
    created_in = data.created_in(per["start_utc"], per["end_utc"], recs)
    created_prev = data.created_in(per["prev_start_utc"], per["prev_end_utc"], recs)
    reopened = {c["rec"]["_id"] for c in data.status_changes(per["start_utc"], per["end_utc"])
                if c["rec"]["_id"] in ids and (REOPEN_RX.search(c["new"]) or
                                                (c["old_group"] == "closed" and c["new_group"] != "closed"))}
    now_utc = datetime.now(timezone.utc)
    open_recs = [r for r in recs if r["group"] != "closed"]
    oldest = max(open_recs, key=lambda r: now_utc - (r["created_at"] or now_utc), default=None)
    # status columns: every status option label across entity screens, in order
    statuses: List[str] = []
    for e in es:
        if e["status"]:
            for o in e["status"].get("options", []):
                if (o.get("active", True)) and o["label"] not in statuses:
                    statuses.append(o["label"])
    by_entity: Dict = defaultdict(Counter)
    oldest_by: Dict = {}
    for r in recs:
        if r["group"] == "closed" and r["_id"] not in closed_now:
            continue
        by_entity[r["entity"]][r["status_label"] or "No status"] += 1
        if r["group"] != "closed" and r["created_at"]:
            oldest_by[r["entity"]] = max(oldest_by.get(r["entity"], 0), (now_utc - r["created_at"]).days)
    if any("No status" in c for c in by_entity.values()):
        statuses = ["No status"] + statuses
    table = []
    for row in ent["rows"]:
        c = by_entity.get(row["name"], Counter())
        table.append({"name": row["name"], "cells": [{"n": c.get(s, 0), "group": status_group(s if s != "No status" else "")} for s in statuses],
                      "open": row["open"], "total": sum(c.values()), "oldest": oldest_by.get(row["name"])})
    # ticket list
    def in_group(r):
        if f_group == "all":
            return r["group"] != "closed" or r["_id"] in closed_now
        if f_group == "active":
            return r["group"] != "closed"
        if f_group == "closed":
            return r["_id"] in closed_now
        return r["group"] == f_group
    from .audit import record_refs

    sids = {e["screen"]["_id"]: e for e in es}
    tickets = []
    for r in sorted((r for r in recs if in_group(r)), key=lambda r: r["created_at"] or now_utc):
        e = sids[r["screen_id"]]
        pr = option_label(e["priority"], r.get("data", {}).get(e["priority"]["key"])) if e["priority"] else ""
        tickets.append({"rec": r, "screen": e["screen"], "refs": record_refs(e["screen"], r),
                        "title": _title(e["screen"], r), "priority": pr,
                        "age": (now_utc - r["created_at"]).days if r["created_at"] else None,
                        "track": data.track_by_id.get(r["track"])})
    priorities: List[str] = []
    for e in es:
        if e["priority"]:
            for o in e["priority"].get("options", []):
                if o["label"] not in priorities:
                    priorities.append(o["label"])
    entities = [row["name"] for row in entity_rows(data, per)["rows"]]
    return {"per": per, "groups": GROUPS, "screens": es, "rows": ent["rows"], "emax": ent["max"],
            "statuses": statuses, "table": table, "tickets": tickets[:200], "ticket_total": len(tickets),
            "insights": entity_insights(data, per, ent, now_utc),
            "kpi": {"open": sum(1 for r in recs if r["group"] == "open"),
                    "progress": sum(1 for r in recs if r["group"] == "progress"),
                    "pending": sum(1 for r in recs if r["group"] == "pending"),
                    "reopened": len(reopened),
                    "closed": len(closed_now & ids), "closed_d": _delta(len(closed_now & ids), len(closed_prev & ids)),
                    "created": len(created_in), "created_d": _delta(len(created_in), len(created_prev)),
                    "oldest": oldest, "oldest_days": (now_utc - oldest["created_at"]).days if oldest and oldest["created_at"] else None},
            "filters": {"entity": f_entity, "group": f_group, "priority": f_priority, "screen": f_screen},
            "entities": entities, "priorities": priorities,
            "filter_opts": [
                ("entity", "Entity", [("", "All entities")] + [(n, n) for n in entities], f_entity),
                ("group", "Status", [("active", "Open + pending (not closed)"), ("open", "Open"), ("progress", "In progress"),
                                     ("pending", "Pending / On hold"), ("closed", "Closed in period"), ("all", "All")], f_group),
                ("priority", "Priority", [("", "All priorities")] + [(n, n) for n in priorities], f_priority),
                ("screen", "Track", [("", "All tracks")] + [(str(e["screen"]["_id"]), e["screen"]["name"]) for e in es], f_screen)]}
