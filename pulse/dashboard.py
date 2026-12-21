"""Landing dashboards: Overview, SP Onboarding and Entity tickets.

Everything is worked out from the screens the admin built, so new tracks, fields and
lookup values show up without code changes:

* status:  the screen's dropdown/radio field called "Status"; each option's label is put in
           a group (open / in progress / pending / closed) by its wording.
* busy:    the record owner; only active editors are shown.
* upcoming: date or datetime fields (and table date columns) ticked "Track as upcoming", with a value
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
from . import roles
from .indexing import (CLOSED_RX, PENDING_RX, PROGRESS_RX, UAT_RX, status_field,  # noqa: F401
                       status_group)
from .paging import MAX_SPAN_DAYS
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

REOPEN_RX = re.compile(r"re-?open", re.I)
DUE_RX = re.compile(r"expected|planned|planed|\bdue\b|go.?live|closure|\bend\b|endtime|deadline|target|next follow", re.I)
ENTITY_RX = re.compile(r"(responsible|assigned)[\s_]*entity", re.I)
PRIORITY_RX = re.compile(r"priority|severity", re.I)
GOLIVE_RX = re.compile(r"go.?live", re.I)
LIVE_RX = re.compile(r"\blive\b|on.?boarded", re.I)
NAME_RX = re.compile(r"provider name|\bname\b", re.I)
DATE_CONTROLS = ("date", "datetime")


# ---------------- periods ----------------

PERIODS = {"day": ("Day", 1), "week": ("Week", 7), "month": ("Month", 30), "year": ("Year", 365),
           "custom": ("Custom", None)}
DEFAULT_PERIOD = "day"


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
    kind = args.get("p") if args.get("p") in PERIODS else DEFAULT_PERIOD
    today = timefmt.now_local().replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
    start = end = None
    error = ""
    if kind == "custom":
        try:
            start = datetime.strptime(args.get("from", ""), "%Y-%m-%d")
            end = datetime.strptime(args.get("to", ""), "%Y-%m-%d") + timedelta(days=1)
            if end <= start:
                raise ValueError
            if (end - start).days > MAX_SPAN_DAYS:
                error = "A custom range can be at most 1 year; showing today."
                kind, start, end = DEFAULT_PERIOD, None, None
        except ValueError:
            error = "Pick a valid custom range; showing today."
            kind, start, end = DEFAULT_PERIOD, None, None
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
    """[{key, label, column(optional), due, track}] for every date/datetime field and table date
    column. track: the admin ticked "Track as upcoming activity" for it."""
    out = []
    for f in ScreenRepository.fields(screen):
        if f["control"] in DATE_CONTROLS:
            out.append({"key": f["key"], "label": f["label"], "column": None,
                        "due": bool(DUE_RX.search(f["label"])), "track": bool(f.get("upcoming"))})
        elif f["control"] == "table":
            for c in f.get("columns", []):
                if c.get("control") in DATE_CONTROLS:
                    out.append({"key": f["key"], "label": "%s (%s)" % (c["label"], f["label"]),
                                "column": c["key"], "due": bool(DUE_RX.search(c["label"])),
                                "track": bool(c.get("upcoming"))})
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
    """Tracks and screens the user may see; the records that are not closed (the live working
    set, read once); and, on demand, light copies of records closed or created in a window.
    Counts over long windows run in MongoDB, so the cost does not grow with history."""

    LIGHT_SKIP = ("textarea", "markdown", "table", "file")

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
        self.screen_parent: Dict = {}
        for m in menus:
            if m.get("parent_id") in pid and m.get("screen_id") in self.screens:
                self.screen_parent.setdefault(m["screen_id"], m["parent_id"])
        self.tracks = []
        for i, p in enumerate(parents):
            self.tracks.append({"id": p["_id"], "name": p["name"], "emoji": p.get("emoji") or "•",
                                "acronym": p.get("acronym") or "", "slug": p.get("slug"),
                                "color": TRACK_COLORS[i] if i < len(TRACK_COLORS) else OTHER_COLOR})
        self.track_by_id = {t["id"]: t for t in self.tracks}
        self.status_fields = {sid: status_field(s) for sid, s in self.screens.items()}
        self.match = {"screen_id": {"$in": list(self.screen_parent)}, "deleted": {"$ne": True}}
        self.light = {"screen_id": 1, "menu_id": 1, "owner": 1, "created_by": 1, "created_at": 1,
                      "closed_at": 1, "reopened_at": 1, "number": 1, "sgroup": 1}
        for sc in self.screens.values():
            for f in ScreenRepository.fields(sc):
                if f["control"] not in self.LIGHT_SKIP:
                    self.light["data." + f["key"]] = 1
        self.records = [self._prep(r) for r in db.records.find(
            dict(self.match, sgroup={"$ne": "closed"}), {"history": 0, "comments": 0})]
        self.records = [r for r in self.records if r["track"] is not None]
        self.by_id = {r["_id"]: r for r in self.records}
        self._cache: Dict = {}
        self._dfs: Dict = {}

    def date_fields(self, rec: dict) -> List[dict]:
        """date_fields() of the record's screen, worked out once per screen."""
        sid = rec["screen_id"]
        if sid not in self._dfs:
            self._dfs[sid] = date_fields(self.screens[sid])
        return self._dfs[sid]

    def _prep(self, r: dict) -> dict:
        r["track"] = self.menu_parent.get(r.get("menu_id")) or self.screen_parent.get(r["screen_id"])
        sf = self.status_fields.get(r["screen_id"])
        r["status_label"] = option_label(sf, r.get("data", {}).get(sf["key"])) if sf else ""
        r["group"] = status_group(r["status_label"], sf)
        r["created_at"] = _aware(r.get("created_at"))
        r["closed_at"] = _aware(r.get("closed_at"))
        return r

    def restrict(self, track_id) -> None:
        """Keep one track only (Overview's track filter)."""
        menus = [m for m, p in self.menu_parent.items() if p == track_id]
        screens = [sc for sc, p in self.screen_parent.items() if p == track_id]
        self.match = dict(self.match, **{"$or": [
            {"menu_id": {"$in": menus}},
            {"menu_id": {"$nin": list(self.menu_parent)}, "screen_id": {"$in": screens}}]})
        self.records = [r for r in self.records if r["track"] == track_id]
        self.by_id = {r["_id"]: r for r in self.records}
        self._cache = {}

    # ---- windows ----
    def _window(self, field, since, until, extra=None) -> dict:
        return dict(self.match, **{field: {"$gte": since, "$lt": until}}, **(extra or {}))

    def count(self, field, since, until, extra=None) -> int:
        return self.db.records.count_documents(self._window(field, since, until, extra))

    def fetch(self, field, since, until, extra=None) -> List[dict]:
        """Light copies (no long text, tables or files) of records with <field> in the window."""
        key = (field, since, until, repr(extra))
        if key not in self._cache:
            out = []
            for r in self.db.records.find(self._window(field, since, until, extra), self.light):
                r = self._prep(r)
                if r["track"] is not None:
                    out.append(r)
            self._cache[key] = out
        return self._cache[key]

    def closed_in(self, since, until) -> List[dict]:
        return self.fetch("closed_at", since, until, {"sgroup": "closed"})

    def closed_ids(self, since, until) -> set:
        return {r["_id"] for r in self.closed_in(since, until)}

    # ---- counts in MongoDB (long windows hold ~100k closed records a year) ----
    def closed_query(self, since, until, extra=None) -> dict:
        q = self._window("closed_at", since, until, {"sgroup": "closed"})
        return {"$and": [q, extra]} if extra else q

    def closed_count(self, since, until, extra=None) -> int:
        return self.db.records.count_documents(self.closed_query(since, until, extra))

    def group_counts(self, query: dict, by: dict, unwind=()) -> List[dict]:
        """[{<name>: value, ..., "n": count}] grouped in MongoDB; fields in unwind may hold lists
        (each item counts once)."""
        pipe: List[dict] = [{"$match": query}] + _group_stages(by, unwind)
        out = []
        for row in self.db.records.aggregate(pipe):
            ids = row["_id"] if isinstance(row["_id"], dict) else {}
            item = {k: ids.get(k) for k in by}
            item["n"] = row["n"]
            out.append(item)
        return out

    def closed_summary(self, since, until, filt: Optional[dict] = None, es=(), edges_utc=None,
                       counts: Optional[Dict[str, dict]] = None) -> Dict:
        """Everything the dashboards need about records closed in [since, until), from ONE pass
        over them in MongoDB ($facet): total, per owner, per trend bucket (edges_utc), per entity
        and status for each entity screen in es, and counts[name] = extra filters to count."""
        key = (since, until, repr(filt), tuple(id(e) for e in es), tuple(edges_utc or ()), repr(counts))
        if key in self._cache:
            return self._cache[key]
        facets: Dict[str, list] = {"total": [{"$count": "n"}],
                                   "owners": _group_stages({"o": "owner", "c": "created_by"})}
        if edges_utc:
            facets["buckets"] = [{"$bucket": {"groupBy": "$closed_at", "boundaries": _naive(edges_utc),
                                              "default": "other", "output": {"n": {"$sum": 1}}}}]
        for i, e in enumerate(es):
            facets["e%d" % i] = [{"$match": {"screen_id": e["screen"]["_id"]}}] + _entity_stages(e)
        for name, q in (counts or {}).items():
            facets["c_" + name] = [{"$match": q}, {"$count": "n"}]
        row = next(iter(self.db.records.aggregate([{"$match": self.closed_query(since, until, filt)},
                                                   {"$facet": facets}])), {})
        first = lambda rows: rows[0]["n"] if rows else 0  # noqa: E731
        out = {"total": first(row.get("total", [])), "owners": Counter(), "buckets": None, "entity": {},
               "counts": {name: first(row.get("c_" + name, [])) for name in (counts or {})}}
        for g in row.get("owners", []):
            ids = g["_id"] if isinstance(g["_id"], dict) else {}
            out["owners"][ids.get("o") or ids.get("c")] += g["n"]
        if edges_utc:
            out["buckets"] = _bucket_counts(row.get("buckets", []), edges_utc)
        for i, e in enumerate(es):
            out["entity"][e["screen"]["_id"]] = _entity_rows_from(e, row.get("e%d" % i, []))
        self._cache[key] = out
        return out

    def buckets(self, field, edges_utc, extra=None) -> List[int]:
        """Records with <field> in each [edges[i], edges[i+1]) bucket, counted in MongoDB."""
        q = self._window(field, edges_utc[0], edges_utc[-1], extra)
        pipe = [{"$match": q}, {"$bucket": {"groupBy": "$" + field, "boundaries": _naive(edges_utc),
                                            "default": "other", "output": {"n": {"$sum": 1}}}}]
        return _bucket_counts(self.db.records.aggregate(pipe), edges_utc)

    def reopened_in(self, since, until) -> List[dict]:
        return self.fetch("reopened_at", since, until)

    def created_count(self, since, until) -> int:
        return self.count("created_at", since, until)

    def created_in(self, since, until, records=None) -> List[dict]:
        return [r for r in (self.records if records is None else records)
                if r["created_at"] and since <= r["created_at"] < until]

    def screen(self, rec):
        return self.screens[rec["screen_id"]]


def _naive(edges_utc) -> list:
    """MongoDB stores naive UTC; $bucket boundaries must compare with it."""
    return [_aware(e).astimezone(timezone.utc).replace(tzinfo=None) for e in edges_utc]


def _bucket_counts(rows, edges_utc) -> List[int]:
    counts = [0] * (len(edges_utc) - 1)
    index = {_aware(e).replace(microsecond=0): i for i, e in enumerate(edges_utc[:-1])}
    for row in rows:
        if isinstance(row["_id"], datetime):
            i = index.get(_aware(row["_id"]).replace(microsecond=0))
            if i is not None:
                counts[i] += row["n"]
    return counts


def _group_stages(by: dict, unwind=()) -> List[dict]:
    stages = [{"$unwind": {"path": "$" + p, "preserveNullAndEmptyArrays": True}} for p in unwind]
    return stages + [{"$group": {"_id": {k: "$" + v for k, v in by.items()}, "n": {"$sum": 1}}}]


def _entity_stages(e: dict) -> List[dict]:
    by = {"e": "data." + e["field"]["key"]}
    if e["status"]:
        by["s"] = "data." + e["status"]["key"]
    return _group_stages(by, unwind=[by["e"]])


def _entity_rows_from(e: dict, rows) -> List[dict]:
    """[{"entity": label, "status": label, "n"}] from _entity_stages() output."""
    f, sf = e["field"], e["status"]
    out = []
    for row in rows:
        ids = row["_id"] if isinstance(row["_id"], dict) else {}
        out.append({"entity": option_label(f, ids.get("e")) or "Not set",
                    "status": option_label(sf, ids.get("s")) if sf else "", "n": row["n"]})
    return out


def _editors(db) -> List[dict]:
    return sorted(db.users.find({"active": True, "role": "editor"}, {"username": 1, "display_name": 1}),
                  key=lambda u: (u.get("display_name") or u["username"]).lower())


def _delta(now: int, before: int) -> Dict:
    d = now - before
    return {"diff": d, "before": before, "arrow": "▲" if d > 0 else ("▼" if d < 0 else "="),
            "text": ("%+d" % d) if d else "no change"}


def _trend_edges(per: Dict):
    """(local bucket starts, label format): hours for one day, days up to 31, weeks up to 120,
    months beyond."""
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
    return edges, fmt, [timefmt.local_day_start_utc(e) for e in edges] + [per["end_utc"]]


def _trend(data: Data, per: Dict, closed: List[int]) -> Dict:
    """Created vs closed per bucket; closed comes from Data.closed_summary."""
    edges, fmt, edges_utc = _trend_edges(per)
    created = data.buckets("created_at", edges_utc)
    return {"labels": [e.strftime(fmt) for e in edges], "created": created, "closed": closed,
            "max": max(created + closed + [1])}


UPCOMING_LIMIT = 300


def _upcoming(data: Data, now: datetime, days: int) -> List[dict]:
    """One row per open ticket: its next tracked date in the coming <days> (today included),
    with how many more tracked dates it has in that window."""
    until = now + timedelta(days=days)
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    items = []
    for r in data.records:
        if r["group"] == "closed":
            continue
        hits = []
        for df in data.date_fields(r):
            if not df["track"]:
                continue
            for v in date_values(r, df):
                if now <= v < until or (v.date() == today.date() and v.hour == 0 and v.minute == 0):
                    hits.append((v, df["label"]))
        if hits:
            hits.sort(key=lambda h: h[0])
            items.append({"when": hits[0][0], "field": hits[0][1], "more": len(hits) - 1, "rec": r,
                          "screen": data.screen(r), "track": data.track_by_id.get(r["track"])})
    items.sort(key=lambda x: x["when"])
    return items


def _overdue(data: Data, rec: dict, today: datetime) -> Optional[int]:
    """Days the record is overdue (by its earliest passed due-like date), else None."""
    if rec["group"] == "closed":
        return None
    worst = None
    for df in data.date_fields(rec):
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
        f = roles.field(s, "entity", allowed=OPTION_CONTROLS)
        if f:
            out.append({"screen": s, "field": f, "priority": roles.field(s, "priority"),
                        "status": data.status_fields.get(sid)})
    return out


def set_entity(r: dict, e: dict) -> None:
    """r["entities"]: every entity label of the record (multi-select fields can hold several);
    r["entity"]: them joined, for display."""
    f = e["field"]
    v = r.get("data", {}).get(f["key"])
    vals = v if isinstance(v, list) else ([v] if v not in (None, "") else [])
    labels = [option_label(f, x) for x in vals] or ["Not set"]
    r["entities"] = labels
    r["entity"] = ", ".join(labels)


def _labels_to_values(field: Optional[dict], label: str) -> list:
    """Stored values whose option label is <label> ("Not set" = empty)."""
    if label == "Not set":
        return [None, "", []]
    return [o["value"] for o in (field or {}).get("options", []) if o["label"] == label]


def entity_rows(data: Data, per: Dict, records_filter=None, summary=None, es=None) -> Dict:
    """Entities (all lookup values, so new ones appear at once) with counts per status group:
    open groups as of now (from the open records in memory), closed = closed in the period
    (counted in MongoDB by Data.closed_summary; pass the summary when the caller already has one).
    records_filter(r, e) keeps open records; the summary must use the same filter."""
    es = entity_screens(data) if es is None else es
    names: List[str] = []
    for e in es:
        for o in e["field"].get("options", []):
            if o.get("active", True) and o["label"] not in names:
                names.append(o["label"])
    rows = {n: Counter() for n in names}
    recs = []
    sids = {e["screen"]["_id"]: e for e in es}
    for r in data.records:
        e = sids.get(r["screen_id"])
        if not e:
            continue
        set_entity(r, e)
        if records_filter and not records_filter(r, e):
            continue
        recs.append(r)
        for name in r["entities"]:
            rows.setdefault(name, Counter())[r["group"]] += 1
    if summary is None:
        summary = data.closed_summary(per["start_utc"], per["end_utc"], es=es)
    closed = []
    for e in es:
        for c in summary["entity"].get(e["screen"]["_id"], []):
            closed.append(c)
            rows.setdefault(c["entity"], Counter())["closed"] += c["n"]
    out = [{"name": n, "counts": [c.get(k, 0) for k, _, _ in GROUPS], "total": sum(c.values()),
            "open": sum(c.get(k, 0) for k in ("open", "progress", "pending"))} for n, c in rows.items()]
    out.sort(key=lambda x: (-x["open"], -x["total"], x["name"]))
    return {"rows": out, "max": max([x["total"] for x in out] + [1]), "screens": es, "records": recs,
            "closed": closed, "keep": records_filter}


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
                for name in r["entities"]:
                    stale[name] += 1
                    oldest[name] = max(oldest.get(name, 0), age)
    if stale:
        name, n = stale.most_common(1)[0]
        tips.append({"icon": "⏱", "html": "<b>%d %s issue%s</b> pending more than 7 days (oldest %d days)." % (
            n, name, "" if n == 1 else "s", oldest[name])})
    closers = sorted(ent["rows"], key=lambda x: -x["counts"][3])
    if closers and closers[0]["counts"][3]:
        tips.append({"icon": "✓", "html": "<b>%s</b> had the most issues closed in %s: %d." % (
            closers[0]["name"], per["label"], closers[0]["counts"][3])})
    reopened = Counter()
    sids = {e["screen"]["_id"]: e for e in ent["screens"]}
    for r in data.reopened_in(per["start_utc"], per["end_utc"]):
        e = sids.get(r["screen_id"])
        if e:
            set_entity(r, e)
            if not ent["keep"] or ent["keep"](r, e):
                for name in r["entities"]:
                    reopened[name] += 1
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
    tid = next((t["id"] for t in data.tracks if str(t["id"]) == track_filter), None)
    if tid is not None:
        data.restrict(tid)
    else:
        track_filter = ""
    open_recs = [r for r in data.records if r["group"] != "closed"]
    created = data.created_count(per["start_utc"], per["end_utc"])
    created_prev = data.created_count(per["prev_start_utc"], per["prev_end_utc"])
    es = entity_screens(data)
    summary = data.closed_summary(per["start_utc"], per["end_utc"], es=es, edges_utc=_trend_edges(per)[2])
    closed = summary["total"]
    closed_prev = data.closed_count(per["prev_start_utc"], per["prev_end_utc"])
    open_start = len(open_recs) - created + closed
    overdue = {r["_id"]: d for r in open_recs for d in [_overdue(data, r, today)] if d is not None}
    upcoming = _upcoming(data, now_local, 7)
    editors = _editors(db)
    heat = []
    owned = defaultdict(list)
    for r in open_recs:
        owned[r.get("owner")].append(r)
    closed_by = summary["owners"]
    last = {}
    for u in editors:  # latest audit entry per editor: one indexed lookup each
        a = db.audit.find_one({"username": u["username"]}, {"at": 1}, sort=[("at", -1)])
        if a:
            last[u["username"]] = _aware(a["at"])
    hmax = 1
    for u in editors:
        mine = owned.get(u["username"], [])
        counts = Counter(r["track"] for r in mine)
        cells = [counts.get(t["id"], 0) for t in data.tracks]
        hmax = max([hmax] + cells)
        heat.append({"user": u, "cells": cells, "open": len(mine),
                     "overdue": sum(1 for r in mine if r["_id"] in overdue),
                     "closed": closed_by.get(u["username"], 0),
                     "last": last.get(u["username"])})
    for row in heat:
        row["levels"] = [0 if v == 0 else min(5, 1 + int(4 * v / hmax)) for v in row["cells"]]
    ent = entity_rows(data, per, summary=summary, es=es)
    return {"per": per, "tracks": data.tracks, "track_filter": track_filter,
            "track_opts": [("", "All tracks")] + [(str(t["id"]), t["name"]) for t in data.tracks],
            "kpi": {"open": len(open_recs), "open_d": _delta(len(open_recs), open_start),
                    "created": created, "created_d": _delta(created, created_prev),
                    "closed": closed, "closed_d": _delta(closed, closed_prev),
                    "overdue": len(overdue), "overdue_max": max(overdue.values()) if overdue else 0,
                    "due7": len(upcoming), "due_today": sum(1 for u in upcoming if u["when"].date() == today.date())},
            "heat": heat, "heat_colors": HEAT, "upcoming": upcoming[:UPCOMING_LIMIT], "upcoming_total": len(upcoming), "today": today, "trend": _trend(data, per, summary["buckets"]),
            "entities": ent["rows"], "entity_max": ent["max"], "has_entities": bool(ent["screens"]),
            "insights": entity_insights(data, per, ent, datetime.now(timezone.utc)),
            "groups": GROUPS}


def sp_onboarding(db, user, args) -> Dict:
    per = period(args)
    data = Data(db, user)
    screen = next((s for s in data.screens.values() if roles.role_field(s, "go_live")), None) or \
        next((s for s in data.screens.values() if roles.field(s, "go_live")), None)
    out = {"per": per, "screen": screen, "groups": GROUPS}
    if screen is None:
        return out
    golive = roles.field(screen, "go_live")
    sf = data.status_fields.get(screen["_id"])
    # one screen and a small track: its closed (live) providers are read too, for the pipeline
    closed_all = [data._prep(r) for r in db.records.find(
        dict(data.match, screen_id=screen["_id"], sgroup="closed"), data.light)]
    recs = [r for r in data.records if r["screen_id"] == screen["_id"]] + \
        [r for r in closed_all if r["track"] is not None]
    mix_fields = [f for f in ScreenRepository.fields(screen)
                  if f["control"] in ("dropdown", "radio", "checkbox", "multiselect", "multidropdown")
                  and f is not sf and f.get("role") not in ("ref_id", "ref_type")
                  and not (not f.get("role") and re.search(r"\bref", f["label"], re.I))
                  and (f["control"] == "checkbox" or 1 < len(f.get("options", [])) <= 10)][:4]
    filters = {}
    for f in mix_fields:
        if f["control"] in ("dropdown", "radio") and args.get("f_" + f["key"]):
            filters[f["key"]] = args.get("f_" + f["key"])
    if filters:
        recs = [r for r in recs if all(r.get("data", {}).get(k) == v for k, v in filters.items())]

    def stage(r):
        lbl = r["status_label"]
        opt = next((o for o in (sf or {}).get("options", []) if o["label"] == lbl), None) if lbl else None
        if opt and opt.get("group"):           # the admin said what this status counts as
            return {"closed": "live", "cancelled": "closed", "pending": "hold"}.get(opt["group"], "onboarding")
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
    def live_between(since, until):
        return {r["_id"] for r in recs if r["stage"] == "live" and r.get("closed_at")
                and since <= r["closed_at"] < until}

    went_live = live_between(per["start_utc"], per["end_utc"])
    went_live_prev = live_between(per["prev_start_utc"], per["prev_end_utc"])
    upcoming = sorted([r for r in recs if r["stage"] != "live" and r["golive"] and today <= r["golive"] < today + timedelta(days=30)],
                      key=lambda r: r["golive"])
    # pipeline: every status option, in the admin's order, plus records with no status
    pipeline = []
    if sf:
        for o in sf.get("options", []):
            n = sum(1 for r in recs if r.get("data", {}).get(sf["key"]) == o["value"])
            if o.get("active", True) or n:
                pipeline.append({"label": o["label"], "count": n, "color": _stage_color(status_group(o["label"], sf), o["label"])})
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
    name_f = roles.field(screen, "name", allowed=("text",))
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


TICKET_LIMIT = 200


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
        if f_entity and f_entity not in r["entities"]:
            return False
        if f_priority:
            pf = e["priority"]
            if not pf or option_label(pf, r.get("data", {}).get(pf["key"])) != f_priority:
                return False
        return True

    def mongo_keep(e):
        """keep() as a MongoDB query for one entity screen; None leaves the screen out."""
        if f_screen and str(e["screen"]["_id"]) != f_screen:
            return None
        q = {}
        if f_entity:
            q["data." + e["field"]["key"]] = {"$in": _labels_to_values(e["field"], f_entity)}
        if f_priority:
            if not e["priority"]:
                return None
            q["data." + e["priority"]["key"]] = {"$in": _labels_to_values(e["priority"], f_priority)}
        return q

    kept = [(e, q) for e in es for q in [mongo_keep(e)] if q is not None]
    closed_filter = {"$or": [dict(q, screen_id=e["screen"]["_id"]) for e, q in kept]} if kept else {"_id": None}
    s_utc, e_utc, ps_utc, pe_utc = per["start_utc"], per["end_utc"], per["prev_start_utc"], per["prev_end_utc"]
    in_now = {"created_at": {"$gte": s_utc, "$lt": e_utc}}
    in_prev = {"created_at": {"$gte": ps_utc, "$lt": pe_utc}}
    summary = data.closed_summary(s_utc, e_utc, closed_filter, es=[e for e, _ in kept],
                                  counts={"created_now": in_now, "created_prev": in_prev})
    prev = data.closed_summary(ps_utc, pe_utc, closed_filter, counts={"created_prev": in_prev})
    ent = entity_rows(data, per, keep, summary=summary, es=es)
    recs = ent["records"]  # open now, after the filters; closed ones are counted in MongoDB
    sids = {e["screen"]["_id"]: e for e in es}
    closed_n, closed_prev_n = summary["total"], prev["total"]
    # created in the period and still open, or closed since
    created_n = len(data.created_in(s_utc, e_utc, recs)) + summary["counts"]["created_now"]
    created_prev_n = (len(data.created_in(ps_utc, pe_utc, recs)) + summary["counts"]["created_prev"]
                      + prev["counts"]["created_prev"])
    reopened = set()
    for r in data.reopened_in(s_utc, e_utc):
        e = sids.get(r["screen_id"])
        if e:
            set_entity(r, e)
            if keep(r, e):
                reopened.add(r["_id"])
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
        for name in r["entities"]:
            by_entity[name][r["status_label"] or "No status"] += 1
            if r["created_at"]:
                oldest_by[name] = max(oldest_by.get(name, 0), (now_utc - r["created_at"]).days)
    for c in ent["closed"]:
        by_entity[c["entity"]][c["status"] or "No status"] += c["n"]
    if any("No status" in c for c in by_entity.values()):
        statuses = ["No status"] + statuses
    table = []
    for row in ent["rows"]:
        c = by_entity.get(row["name"], Counter())
        table.append({"name": row["name"], "cells": [{"n": c.get(s, 0), "group": status_group(s if s != "No status" else "")} for s in statuses],
                      "open": row["open"], "total": sum(c.values()), "oldest": oldest_by.get(row["name"])})
    # ticket list: oldest first, at most TICKET_LIMIT shown
    from .audit import record_refs

    chosen = sorted((r for r in recs if f_group in ("all", "active") or r["group"] == f_group),
                    key=lambda r: r["created_at"] or now_utc)
    ticket_total = len(chosen)
    if f_group in ("all", "closed"):
        closed_docs = [data._prep(r) for r in db.records.find(data.closed_query(s_utc, e_utc, closed_filter))
                       .hint("closed").sort("created_at", 1).limit(TICKET_LIMIT)]
        for r in closed_docs:
            set_entity(r, sids[r["screen_id"]])
        chosen = sorted(chosen + closed_docs, key=lambda r: r["created_at"] or now_utc)
        ticket_total += closed_n
    tickets = []
    for r in chosen[:TICKET_LIMIT]:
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
    entities: List[str] = []
    for e in es:
        for o in e["field"].get("options", []):
            if o.get("active", True) and o["label"] not in entities:
                entities.append(o["label"])
    return {"per": per, "groups": GROUPS, "screens": es, "rows": ent["rows"], "emax": ent["max"],
            "statuses": statuses, "table": table, "tickets": tickets, "ticket_total": ticket_total,
            "insights": entity_insights(data, per, ent, now_utc),
            "kpi": {"open": sum(1 for r in recs if r["group"] == "open"),
                    "progress": sum(1 for r in recs if r["group"] == "progress"),
                    "pending": sum(1 for r in recs if r["group"] == "pending"),
                    "reopened": len(reopened),
                    "closed": closed_n, "closed_d": _delta(closed_n, closed_prev_n),
                    "created": created_n, "created_d": _delta(created_n, created_prev_n),
                    "oldest": oldest, "oldest_days": (now_utc - oldest["created_at"]).days if oldest and oldest["created_at"] else None},
            "filters": {"entity": f_entity, "group": f_group, "priority": f_priority, "screen": f_screen},
            "entities": entities, "priorities": priorities,
            "filter_opts": [
                ("entity", "Entity", [("", "All entities")] + [(n, n) for n in entities], f_entity),
                ("group", "Status", [("active", "Open + pending (not closed)"), ("open", "Open"), ("progress", "In progress"),
                                     ("pending", "Pending / On hold"), ("closed", "Closed in period"), ("all", "All")], f_group),
                ("priority", "Priority", [("", "All priorities")] + [(n, n) for n in priorities], f_priority),
                ("screen", "Track", [("", "All tracks")] + [(str(e["screen"]["_id"]), e["screen"]["name"]) for e in es], f_screen)]}


# ---------------- cache ----------------

CACHE_SECONDS = 120
_CACHE: Dict = {}


def cached(fn, db, user, args) -> Dict:
    """fn(db, user, args), kept for CACHE_SECONDS per user and filter (per server process).
    Not used in tests."""
    import time

    from flask import current_app

    if current_app.config.get("TESTING"):
        return fn(db, user, args)
    pairs = args.items(multi=True) if hasattr(args, "getlist") else args.items()
    key = (fn.__name__, str(user.doc["_id"]), user.doc.get("role"),
           repr(sorted((user.doc.get("menu_access") or {}).items())), tuple(sorted(pairs)))
    now = time.monotonic()
    hit = _CACHE.get(key)
    if hit and now - hit[0] < CACHE_SECONDS:
        return hit[1]
    value = fn(db, user, args)
    if len(_CACHE) > 200:
        for k in [k for k, v in _CACHE.items() if now - v[0] >= CACHE_SECONDS] or list(_CACHE)[:100]:
            _CACHE.pop(k, None)
    _CACHE[key] = (now, value)
    return value
