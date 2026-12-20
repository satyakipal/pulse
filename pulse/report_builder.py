"""Report builder: monthly, weekly and custom-range reports that the system fills from data and
people finish in the portal.

A report is a list of sections. Every section is filled from Pulse when the report is built
(and again on "Refresh from data"); every number, cell and title can then be changed by hand.
A value that someone changed is kept on refresh: each editable value stores what the data said
(`data`) next to what is shown (`value`), so the page can mark edited values and switch them
back. Notes are Markdown, typed by hand or fetched from a ticket's follow-up timeline
(its comments).

Collections
  rb_reports   one document per report (the current draft, its sections, finals made from it)
  rb_versions  a snapshot of the sections at every save (draft history, restore)
  rb_finals    the generated, clean report (HTML) of each final version

Section types
  summary  KPI cards, open tickets by age per group field, top categories (new and resolved)
  tickets  KPI cards and a ticket table with a Markdown note per ticket
  chart    KPI cards, a bar/line chart of tickets per period by a field, and highlights
  incidents  incident list with duration, availability / downtime KPIs, impact by entity
  tally    counts by priority across ticket types, with grand totals
  grid     a status grid: rows people keep (servers, systems) with one status per week or day
  text     a Markdown text block only

Any ticket section can also show count tiles: one KPI card per value of an option field
(for example releases by release type).
"""
import copy
import html
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from pymongo import ReturnDocument

from . import timefmt
from .indexing import hide_cancelled, status_field
from .screens import ScreenRepository
from .util import new_id, utcnow

KINDS = [("monthly", "Monthly"), ("weekly", "Weekly"), ("custom", "Custom range")]
TYPES = [("summary", "Ticket summary: KPIs, open tickets by age, top categories"),
         ("tickets", "Ticket list: KPIs, count tiles and tickets with notes"),
         ("chart", "Dashboard: KPIs, chart and highlights"),
         ("incidents", "Incidents and availability: incident list, availability, downtime, impact by entity"),
         ("tally", "Tickets tally: counts by priority across ticket types"),
         ("query", "Tickets picked with a query"),
         ("grid", "Status grid: your own rows (e.g. servers) with a status per week"),
         ("text", "Text only")]
NO_TICKETS = ("text", "grid", "tally")
QUERY_TYPE = "query"   # sections not tied to one ticket type
KPIS = [("open", "Open tickets", "at end of period"), ("new", "New tickets", "this period"),
        ("resolved", "Resolved", "this period"), ("closed", "Closed tickets", "this period"),
        ("avg", "Avg resolution time", "past 3 periods")]
INC_KPIS = [("avail_all", "Overall availability", "all incidents of this type"),
            ("avail", "Availability", "these incidents"), ("downtime", "Downtime (min)", "these incidents"),
            ("count", "Incidents", "this period")]
DEFAULT_KPIS = {"summary": ["open", "new", "closed"], "tickets": ["open", "new", "resolved", "closed", "avg"],
                "chart": ["open", "new", "resolved", "closed", "avg"], "incidents": ["avail_all", "avail", "downtime"],
                "text": [], "grid": [], "tally": []}
COUNT_BASIS = [("active", "Created, closed or open in the period (same as the ticket list)"),
               ("new", "Created in the period"), ("closed", "Closed in the period")]
TALLY_BASIS = [("new", "Created in the period"), ("open", "Open at the end of the period"),
               ("closed", "Closed in the period")]
FILTER_OPS = [("is", "is"), ("not", "is not")]
MAX_FILTERS = 3
MAX_SOURCES = 4
MAX_INCIDENTS = 200
DEFAULT_STATES = "OK, Warning, Down"
STATE_COLOURS = ["#1a7f37", "#b7791f", "#c62828"]   # dot only, next to the word; never a cell background
START_HINT = re.compile(r"start|from|begin|occur|detect|open", re.I)
END_HINT = re.compile(r"end|resol|restor|close|until|to\b", re.I)
DURATION_HINT = re.compile(r"duration|downtime|minutes", re.I)
CHART_TYPES = [("grouped", "Grouped bars"), ("stacked", "Stacked bars"), ("line", "Line"), ("table", "Table only")]
AGE_BUCKETS = [("0–14", 0, 14), ("15–30", 15, 30), (">30", 31, None)]
RESOLVED_RX = re.compile(r"resolv|monitor", re.I)
GROUP_HINT = re.compile(r"entity", re.I)
CATEGORY_HINT = re.compile(r"categor", re.I)
PRIORITY_HINT = re.compile(r"priority|severity", re.I)
MAX_TICKETS = 300        # rows a ticket list fills from data
LIST_SETS = ("open", "new", "resolved", "closed")   # KPI cards whose tickets a list can show
MAX_AGE_ROWS = 30
MAX_SERIES = 6
KEEP_VERSIONS = 100
MAX_CUSTOM_DAYS = 366
OPTION_CONTROLS = ("dropdown", "radio", "multidropdown", "multiselect")
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17"]


class BuilderError(ValueError):
    pass


# ------------------------------------------------------------------ periods
def _aware(d: Optional[datetime]) -> Optional[datetime]:
    if d is None:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _start(day: date) -> datetime:
    return timefmt.local_day_start_utc(datetime(day.year, day.month, day.day))


def _month_add(day: date, months: int) -> date:
    y, m = divmod(day.year * 12 + day.month - 1 + months, 12)
    return date(y, m + 1, 1)


def _fmt_range(a: date, b: date) -> str:
    """Inclusive local dates as "8–14 Dec 2026", "28 Nov – 4 Dec 2026", "1 Dec 2026 – 3 Jan 2027"."""
    if a == b:
        return "%d %s" % (a.day, a.strftime("%b %Y"))
    if a.year != b.year:
        return "%d %s – %d %s" % (a.day, a.strftime("%b %Y"), b.day, b.strftime("%b %Y"))
    if a.month != b.month:
        return "%d %s – %d %s" % (a.day, a.strftime("%b"), b.day, b.strftime("%b %Y"))
    return "%d–%d %s" % (a.day, b.day, b.strftime("%b %Y"))


def period(kind: str, value: str = "", date_from: str = "", date_to: str = "",
           today: Optional[date] = None) -> Dict:
    """The report window. monthly: value "YYYY-MM"; weekly: value = any date in the week
    ("YYYY-MM-DD"); custom: date_from/date_to inclusive. Empty value = the last full month/week.

    Returns {kind, key, label, start, end (UTC, end exclusive), first, last (local dates),
    prev_label, prev_start, prev_end, days}."""
    today = today or timefmt.now_local().date()
    if kind == "monthly":
        if value:
            m = re.fullmatch(r"(\d{4})-(\d{2})", value.strip())
            if not m or not 1 <= int(m.group(2)) <= 12:
                raise BuilderError("Pick a month.")
            first = date(int(m.group(1)), int(m.group(2)), 1)
        else:
            first = _month_add(date(today.year, today.month, 1), -1)
        nxt = _month_add(first, 1)
        last = nxt - timedelta(days=1)
        pfirst = _month_add(first, -1)
        out = {"label": first.strftime("%b %Y"), "prev_label": pfirst.strftime("%b %Y"),
               "first": first, "last": last, "pfirst": pfirst, "plast": first - timedelta(days=1),
               "key": first.strftime("%Y-%m")}
    elif kind == "weekly":
        if value:
            try:
                day = datetime.strptime(value.strip(), "%Y-%m-%d").date()
            except ValueError:
                raise BuilderError("Pick a week.")
        else:
            day = today - timedelta(days=7)
        first = day - timedelta(days=day.weekday())
        last = first + timedelta(days=6)
        pfirst, plast = first - timedelta(days=7), first - timedelta(days=1)
        out = {"label": _fmt_range(first, last), "prev_label": _fmt_range(pfirst, plast),
               "first": first, "last": last, "pfirst": pfirst, "plast": plast, "key": first.isoformat()}
    elif kind == "custom":
        try:
            first = datetime.strptime((date_from or "").strip(), "%Y-%m-%d").date()
            last = datetime.strptime((date_to or "").strip(), "%Y-%m-%d").date()
        except ValueError:
            raise BuilderError("Pick both dates of the custom range.")
        if last < first:
            raise BuilderError("The end date is before the start date.")
        days = (last - first).days + 1
        if days > MAX_CUSTOM_DAYS:
            raise BuilderError("A custom range can be at most one year.")
        pfirst, plast = first - timedelta(days=days), first - timedelta(days=1)
        out = {"label": _fmt_range(first, last), "prev_label": _fmt_range(pfirst, plast),
               "first": first, "last": last, "pfirst": pfirst, "plast": plast,
               "key": "%s_%s" % (first.isoformat(), last.isoformat())}
    else:
        raise BuilderError("Pick monthly, weekly or a custom range.")
    out.update(kind=kind, start=_start(out["first"]), end=_start(out["last"] + timedelta(days=1)),
               prev_start=_start(out["pfirst"]), prev_end=_start(out["plast"] + timedelta(days=1)),
               days=(out["last"] - out["first"]).days + 1)
    return out


def _shift(p: Dict, back: int) -> Tuple[datetime, datetime, str]:
    """The window `back` periods before the report's (0 = the report's own)."""
    if p["kind"] == "monthly":
        first = _month_add(p["first"], -back)
        nxt = _month_add(first, 1)
        return _start(first), _start(nxt), first.strftime("%b %Y")
    first = p["first"] - timedelta(days=p["days"] * back)
    last = first + timedelta(days=p["days"] - 1)
    label = _fmt_range(first, last) if p["kind"] == "custom" or p["days"] != 7 else \
        "%d %s" % (first.day, first.strftime("%b"))
    return _start(first), _start(last + timedelta(days=1)), label


def stored_period(report: dict) -> Dict:
    p = dict(report["period"])
    for k in ("first", "last", "pfirst", "plast"):
        if isinstance(p.get(k), str):
            p[k] = datetime.strptime(p[k], "%Y-%m-%d").date()
    for k in ("start", "end", "prev_start", "prev_end"):
        p[k] = _aware(p.get(k))
    return p


def _period_doc(p: Dict) -> Dict:
    out = dict(p)
    for k in ("first", "last", "pfirst", "plast"):
        out[k] = p[k].isoformat()
    return out


# ------------------------------------------------------------------ markdown
_INLINE = [
    (re.compile(r"\*\*(.+?)\*\*"), r"<strong>\1</strong>"),
    (re.compile(r"\+\+(.+?)\+\+"), r"<u>\1</u>"),
    (re.compile(r"==(.+?)=="), r"<mark>\1</mark>"),
    (re.compile(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])"), r"<em>\1</em>"),
    (re.compile(r"(?<![\w_])_(?!\s)(.+?)(?<!\s)_(?![\w_])"), r"<em>\1</em>"),
    (re.compile(r"`([^`]+)`"), r"<code>\1</code>"),
]
_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s\"']+)\)")


def _inline(text: str) -> str:
    out = html.escape(text, quote=True)
    out = _LINK.sub(r'<a href="\2" rel="noopener">\1</a>', out)
    for rx, rep in _INLINE:
        out = rx.sub(rep, out)
    return out


def md_html(src: Optional[str]) -> str:
    """Safe Markdown subset to HTML: **bold**, *italic* or _italic_, ++underline++, ==highlight==,
    `code`, [links](https://…), - bullet and 1. numbered lists, # headings, blank-line paragraphs.
    Everything is escaped first, so no HTML from the text gets through."""
    out, para, lst = [], [], None

    def flush_para():
        if para:
            out.append("<p>%s</p>" % "<br>".join(_inline(x) for x in para))
            del para[:]

    for line in (src or "").replace("\r\n", "\n").split("\n"):
        m_ul = re.match(r"^\s*[-*]\s+(.*)", line)
        m_ol = re.match(r"^\s*\d+[.)]\s+(.*)", line)
        if m_ul or m_ol:
            flush_para()
            kind = "ul" if m_ul else "ol"
            if lst != kind:
                if lst:
                    out.append("</%s>" % lst)
                out.append("<%s>" % kind)
                lst = kind
            out.append("<li>%s</li>" % _inline((m_ul or m_ol).group(1)))
            continue
        if lst:
            out.append("</%s>" % lst)
            lst = None
        m_h = re.match(r"^(#{1,3})\s+(.*)", line)
        if m_h:
            flush_para()
            out.append("<h%d>%s</h%d>" % (len(m_h.group(1)) + 3, _inline(m_h.group(2)), len(m_h.group(1)) + 3))
        elif line.strip() in ("---", "***"):
            flush_para()
            out.append("<hr>")
        elif line.strip():
            para.append(line.strip())
        else:
            flush_para()
    flush_para()
    if lst:
        out.append("</%s>" % lst)
    return "".join(out)


def md_pdf(src: Optional[str]) -> str:
    """The same Markdown for fpdf2's markdown cells: **bold**, __italic__, --underline--."""
    text = src or ""
    text = text.replace("--", "–")  # fpdf reads -- as underline
    text = _LINK.sub(r"\1 (\2)", text)
    text = re.sub(r"\+\+(.+?)\+\+", r"--\1--", text)
    text = re.sub(r"\*\*(.+?)\*\*", "\x01\\1\x01", text)
    text = re.sub(r"==(.+?)==", "\x01\\1\x01", text)
    text = re.sub(r"(?<![\w_])_(?!\s)(.+?)(?<!\s)_(?![\w_])", "\x02\\1\x02", text)
    text = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", "\x02\\1\x02", text)
    text = text.replace("\x01", "**").replace("\x02", "__")
    text = re.sub(r"`([^`]+)`", r"\1", text)
    text = re.sub(r"^\s*#{1,3}\s+(.*)$", r"**\1**", text, flags=re.M)
    text = re.sub(r"^\s*[-*]\s+", u"• ", text, flags=re.M)
    return text.strip()


def md_plain(src: Optional[str]) -> str:
    text = _LINK.sub(r"\1", src or "")
    text = re.sub(r"\*\*|\+\+|==|`", "", text)
    text = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"\1", text)
    return text.strip()


# ------------------------------------------------------------------ ticket sets
def screens_of(db, parent_id) -> List[dict]:
    from .bulk_update import screens_of as ids

    return [s for s in (db.screens.find_one({"_id": sid}) for sid in ids(db, parent_id)) if s]


def main_screen(screens: List[dict]) -> Optional[dict]:
    return next((s for s in screens if status_field(s)), screens[0] if screens else None)


def option_fields(screen: Optional[dict]) -> List[dict]:
    return [f for f in ScreenRepository.fields(screen) if f["control"] in OPTION_CONTROLS and f.get("options")] \
        if screen else []


def column_fields(screen: Optional[dict]) -> List[dict]:
    skip = ("file", "table", "markdown")
    return [f for f in ScreenRepository.fields(screen) if f["control"] not in skip] if screen else []


def _labels(field: Optional[dict]) -> Dict:
    return {o["value"]: o["label"] for o in (field or {}).get("options", [])}


def _field(screen: Optional[dict], key: str) -> Optional[dict]:
    if not screen or not key:
        return None
    return next((f for f in ScreenRepository.fields(screen) if f["key"] == key), None)


def filters_of(cfg: Dict) -> List[Dict]:
    """The section's filters: [{key, op: is|not, values: [...]}]. Older sections kept one
    filter_key = filter_value; that still works."""
    if cfg.get("filters") is not None:
        out = []
        for f in cfg["filters"] or []:
            vals = f.get("values") or []
            vals = [vals] if isinstance(vals, str) else list(vals)
            if f.get("key") and vals:
                out.append({"key": f["key"], "op": "not" if f.get("op") == "not" else "is", "values": vals})
        return out
    if cfg.get("filter_key") and cfg.get("filter_value") not in (None, ""):
        return [{"key": cfg["filter_key"], "op": "is", "values": [cfg["filter_value"]]}]
    return []


def unfiltered(cfg: Dict) -> Dict:
    return dict(cfg, filters=[], filter_key="", filter_value="")


class TicketSet:
    """The tickets of one section: a ticket type (parent menu), optionally narrowed by one
    option field = value. Cancelled tickets are left out."""

    def __init__(self, db, cfg: Dict):
        from bson import ObjectId

        self.db = db
        self.cfg = cfg
        pid = cfg.get("parent_id")
        try:
            pid = ObjectId(pid) if isinstance(pid, str) else pid
        except Exception:
            pid = None
        self.parent = db.menus.find_one({"_id": pid}) if pid else None
        self.screens = screens_of(db, pid) if self.parent else []
        self.screen = main_screen(self.screens)
        self.sf = status_field(self.screen) if self.screen else None
        self.base: Dict = {"screen_id": {"$in": [s["_id"] for s in self.screens]}, "deleted": {"$ne": True}}
        hidden = hide_cancelled(self.screens)
        if hidden:
            self.base.update(hidden)
        self.filters: List[Tuple[dict, str, List[str]]] = []
        for flt in filters_of(cfg):
            f = _field(self.screen, flt["key"])
            if not f or not flt["values"]:
                continue
            self.filters.append((f, flt["op"], flt["values"]))
            self.base.setdefault("$and", []).append(
                {"data." + f["key"]: {"$nin" if flt["op"] == "not" else "$in": list(flt["values"])}})
        self.filter_field = self.filters[0][0] if self.filters else None
        self.resolved_values = [o["value"] for o in (self.sf or {}).get("options", [])
                                if RESOLVED_RX.search(o["label"])]

    @property
    def ok(self) -> bool:
        return self.screen is not None

    @property
    def filter_text(self) -> str:
        parts = []
        for f, op, values in self.filters:
            labels = _labels(f)
            parts.append("%s %s %s" % (f["label"], "is not" if op == "not" else "is",
                                       " or ".join(labels.get(v, v) for v in values)))
        return " · ".join(parts)

    def q(self, **extra) -> Dict:
        out = dict(self.base)
        if "$and" in extra:
            out["$and"] = list(out.get("$and", [])) + extra.pop("$and")
        out.update(extra)
        return out

    def open_at(self, end: datetime) -> Dict:
        return self.q(created_at={"$lt": end}, **{"$and": [{"$or": [{"closed_at": None}, {"closed_at": {"$gte": end}}]}]})

    def count(self, query: Dict) -> int:
        return self.db.records.count_documents(query)

    def kpi_query(self, key: str, start: datetime, end: datetime) -> Optional[Dict]:
        """The tickets behind one KPI card (open / new / resolved / closed)."""
        sk = "data." + self.sf["key"] if self.sf else None
        if key == "open":
            return self.open_at(end)
        if key == "new":
            return self.q(created_at={"$gte": start, "$lt": end})
        if key == "resolved":
            if not sk or not self.resolved_values:
                return None
            return self.q(**{sk: {"$in": self.resolved_values}, "updated_at": {"$gte": start, "$lt": end}})
        if key == "closed":
            extra = {sk: {"$nin": self.resolved_values}} if sk and self.resolved_values else {}
            return self.q(closed_at={"$gte": start, "$lt": end}, **extra)
        return None

    def kpi(self, key: str, start: datetime, end: datetime, span: timedelta) -> str:
        if key in LIST_SETS:
            q = self.kpi_query(key, start, end)
            return str(self.count(q)) if q is not None else "0"
        if key == "avg":
            since = end - span * 3
            total, n = 0.0, 0
            for r in self.db.records.find(self.q(closed_at={"$gte": since, "$lt": end}),
                                          {"created_at": 1, "closed_at": 1}).limit(20000):
                a, b = _aware(r.get("created_at")), _aware(r.get("closed_at"))
                if a and b and b >= a:
                    total += (b - a).total_seconds() / 86400.0
                    n += 1
            return ("%d days" % round(total / n)) if n else "–"
        return ""


# ------------------------------------------------------------------ data per section
def _cell(value) -> Dict:
    v = "" if value is None else str(value)
    return {"value": v, "data": v}


def _kpis(ts: TicketSet, p: Dict, keys: List[str]) -> List[Dict]:
    span = p["end"] - p["start"]
    out = []
    for key, label, sub in KPIS:
        if key not in keys:
            continue
        if p["kind"] == "monthly" and key in ("open",):
            sub = "at end of month"
        elif p["kind"] == "monthly" and key in ("new", "resolved", "closed"):
            sub = "this month"
        elif p["kind"] == "weekly" and key in ("new", "resolved", "closed"):
            sub = "this week"
        cur = ts.kpi(key, p["start"], p["end"], span)
        prev = ts.kpi(key, p["prev_start"], p["prev_end"], span)
        out.append({"key": key, "label": _cell(label), "sub": _cell(sub), "value": _cell(cur), "prev": _cell(prev)})
    return out


def _age_table(ts: TicketSet, p: Dict, group_key: str) -> Dict:
    gf = _field(ts.screen, group_key)
    labels = _labels(gf)
    agg = defaultdict(lambda: [0, 0, 0])
    for r in ts.db.records.find(ts.open_at(p["end"]), {"created_at": 1, "data": 1}):
        made = _aware(r.get("created_at"))
        days = (p["end"] - made).days if made else 0
        idx = 0 if days <= 14 else (1 if days <= 30 else 2)
        vals = r.get("data", {}).get(gf["key"]) if gf else None
        vals = vals if isinstance(vals, list) else [vals]
        for v in vals or [None]:
            agg[labels.get(v, "Not set") if v not in (None, "") else "Not set"][idx] += 1
    rows = sorted(agg.items(), key=lambda kv: (-sum(kv[1]), kv[0]))
    if len(rows) > MAX_AGE_ROWS:
        rest = [0, 0, 0]
        for _, v in rows[MAX_AGE_ROWS - 1:]:
            rest = [a + b for a, b in zip(rest, v)]
        rows = rows[:MAX_AGE_ROWS - 1] + [("Other", rest)]
    head = [gf["label"] if gf else "Group"] + [b[0] for b in AGE_BUCKETS] + ["Total"]
    body = [{"id": "d:" + name, "cells": [_cell(name)] + [_cell(n or "") for n in v] + [_cell(sum(v))],
             "hidden": False, "manual": False} for name, v in rows]
    return {"title": _cell("Open tickets by age (days)"), "head": [_cell(h) for h in head], "rows": body,
            "totals": True, "numeric_from": 1}


def _top(ts: TicketSet, p: Dict, cat_key: str, closed: bool, n: int) -> Dict:
    cf = _field(ts.screen, cat_key)
    labels = _labels(cf)
    if closed:
        q = ts.q(closed_at={"$gte": p["start"], "$lt": p["end"]})
    else:
        q = ts.q(created_at={"$gte": p["start"], "$lt": p["end"]})
    c, total = Counter(), 0
    for r in ts.db.records.find(q, {"data": 1}):
        total += 1
        v = r.get("data", {}).get(cf["key"]) if cf else None
        for x in (v if isinstance(v, list) else [v]):
            c[labels.get(x, str(x)) if x not in (None, "") else "Not set"] += 1
    rows = [{"id": "d:" + k, "cells": [_cell(k), _cell(v), _cell("%.1f%%" % (v * 100.0 / total) if total else "")],
             "hidden": False, "manual": False} for k, v in c.most_common(n)]
    title = "Resolved tickets · top categories" if closed else "New tickets · top categories"
    return {"title": _cell(title), "head": [_cell(cf["label"] if cf else "Category"), _cell("Count"), _cell("%")],
            "rows": rows, "totals": False}


def ticket_columns(screen: Optional[dict]) -> List[str]:
    """Default columns of a ticket list: title, entity/priority option fields, reported, status."""
    from . import roles

    cols = ["title"]
    for f in roles.fields_like(screen, "entity") + roles.fields_like(screen, "priority"):
        if f.get("options") and f["key"] not in cols and len(cols) < 4:
            cols.append(f["key"])
    return cols + ["created", "status"]


def column_label(screen: Optional[dict], key: str) -> str:
    fixed = {"number": "Ticket", "title": "Issue", "created": "Reported", "status": "Status",
             "owner": "Owner", "closed": "Closed", "duration": "Duration (min)", "counted": "Counted as"}
    if key in fixed:
        return fixed[key]
    f = _field(screen, key[len(FIELD):] if key.startswith(FIELD) else key)
    return f["label"] if f else key


FIELD = "field:"   # a screen field whose key is also a built-in column (title, status...)


def _cell_for(ts: TicketSet, r: dict, key: str) -> str:
    from .audit import record_title
    from .records import display_value, user_directory

    d = r.get("data", {})
    if key.startswith(FIELD):
        key = key[len(FIELD):]
    elif key == "title":
        title = record_title(ts.screen, r)
        return ("%s · %s" % (r.get("number", ""), title)).strip(" ·") if title else r.get("number", "")
    elif key == "number":
        return r.get("number", "")
    elif key == "created":
        return timefmt.fmt(r.get("created_at"), "%d %b %Y", with_label=False)
    elif key == "closed":
        return timefmt.fmt(r.get("closed_at"), "%d %b %Y", with_label=False)
    elif key == "status":
        return _labels(ts.sf).get(d.get(ts.sf["key"]), "") if ts.sf else ""
    elif key == "duration":
        m = duration_min(ts, r)
        return "" if m is None else str(m)
    elif key == "owner":
        u = r.get("owner") or r.get("created_by") or ""
        return (user_directory().get(u) or {}).get("name", u)
    f = _field(ts.screen, key)
    if not f:
        return ""
    v = d.get(key)
    if isinstance(v, datetime):
        return v.strftime("%d %b %Y, %I:%M %p" if f.get("data_type") == "datetime" else "%d %b %Y")
    return display_value(f, v)


SET_LABELS = {"open": "Open", "new": "New", "resolved": "Resolved", "closed": "Closed"}


def _tickets(ts: TicketSet, p: Dict, columns: List[str], sets: Optional[List[str]] = None,
             counted: bool = True) -> Dict:
    """The tickets behind the section's KPI cards (open at end, new, resolved, closed), so the
    list and the cards count the same tickets. "Counted as" says which card(s) each one is in."""
    sets = [k for k in (sets or []) if k in LIST_SETS]
    tags: Dict = defaultdict(list)
    if sets:
        for k in sets:
            q = ts.kpi_query(k, p["start"], p["end"])
            if q is None:
                continue
            for r in ts.db.records.find(q, {"_id": 1}):
                tags[r["_id"]].append(SET_LABELS[k])
        q = {"_id": {"$in": list(tags)}}
    else:
        q = ts.q(**{"$and": [{"$or": [
            {"created_at": {"$gte": p["start"], "$lt": p["end"]}},
            {"closed_at": {"$gte": p["start"], "$lt": p["end"]}},
            {"created_at": {"$lt": p["end"]}, "closed_at": None},
        ]}]})
    keys = list(columns) + (["counted"] if counted and sets and "counted" not in columns else [])
    total = ts.count(q)
    rows = []
    for r in ts.db.records.find(q).sort("created_at", 1).limit(MAX_TICKETS):
        cells = [_cell(" · ".join(tags.get(r["_id"], [])) if k == "counted" else _cell_for(ts, r, k)) for k in keys]
        rows.append({"id": "r:%s" % r["_id"], "record_id": str(r["_id"]), "screen_id": str(r["screen_id"]),
                     "number": r.get("number", ""), "cells": cells, "note": "", "hidden": False, "manual": False})
    return {"title": _cell("Ticket details"), "head": [_cell(column_label(ts.screen, k)) for k in keys], "rows": rows,
            "totals": False, "keys": keys, "kind": "list", "notes": True, "total": total}


def _chart(ts: TicketSet, p: Dict, series_key: str, periods: int) -> Dict:
    sf = _field(ts.screen, series_key)
    labels = _labels(sf)
    windows = [_shift(p, back) for back in range(periods - 1, -1, -1)]
    counts = []
    for a, b, _ in windows:
        c = Counter()
        for r in ts.db.records.find(ts.q(created_at={"$gte": a, "$lt": b}), {"data": 1}):
            v = r.get("data", {}).get(sf["key"]) if sf else None
            for x in (v if isinstance(v, list) else [v]):
                c[labels.get(x, str(x)) if x not in (None, "") else "Not set"] += 1
        counts.append(c)
    totals = Counter()
    for c in counts:
        totals.update(c)
    names = [k for k, _ in totals.most_common(MAX_SERIES)] if sf else []
    if not sf:
        names = ["Tickets created"]
        counts = [Counter({"Tickets created": sum(c.values())}) for c in counts]
    return {"title": _cell("Tickets by %s · last %d periods" % (sf["label"].lower(), periods) if sf
                           else "Tickets created · last %d periods" % periods),
            "periods": [_cell(w[2]) for w in windows],
            "series": [{"id": "d:" + n, "name": _cell(n), "values": [_cell(c.get(n, 0)) for c in counts],
                        "hidden": False, "manual": False} for n in names],
            "type": "grouped", "show_values": True}


# ------------------------------------------------------------------ count tiles (any ticket section)
def _basis_query(ts: TicketSet, a: datetime, b: datetime, basis: str) -> Dict:
    if basis == "new":
        return ts.q(created_at={"$gte": a, "$lt": b})
    if basis == "closed":
        return ts.q(closed_at={"$gte": a, "$lt": b})
    return ts.q(**{"$and": [{"$or": [
        {"created_at": {"$gte": a, "$lt": b}},
        {"closed_at": {"$gte": a, "$lt": b}},
        {"created_at": {"$lt": b}, "closed_at": None},
    ]}]})


def _count_by(ts: TicketSet, query: Dict, f: dict) -> Counter:
    c = Counter()
    for r in ts.db.records.find(query, {"data." + f["key"]: 1}):
        v = r.get("data", {}).get(f["key"])
        for x in (v if isinstance(v, list) else [v]):
            if x not in (None, ""):
                c[x] += 1
    return c


def _count_tiles(ts: TicketSet, p: Dict, key: str, basis: str) -> List[Dict]:
    """One KPI card per option of an option field: tickets of that value in the period."""
    f = _field(ts.screen, key)
    if not f:
        return []
    cur = _count_by(ts, _basis_query(ts, p["start"], p["end"], basis), f)
    prev = _count_by(ts, _basis_query(ts, p["prev_start"], p["prev_end"], basis), f)
    opts = [o for o in f.get("options", []) if cur.get(o["value"]) or prev.get(o["value"])] or f.get("options", [])
    word = {"monthly": "this month", "weekly": "this week"}.get(p["kind"], "this period")
    sub = {"new": "created " + word, "closed": "closed " + word}.get(basis, word)
    return [{"key": "cnt:" + o["value"], "label": _cell(o["label"]), "sub": _cell(sub),
             "value": _cell("%02d" % cur.get(o["value"], 0)), "prev": _cell("%02d" % prev.get(o["value"], 0))}
            for o in opts[:8]]


# ------------------------------------------------------------------ incidents and availability
def _local_naive(d: datetime) -> datetime:
    return timefmt.to_local(d).replace(tzinfo=None)


def date_fields(screen: Optional[dict]) -> List[dict]:
    return [f for f in ScreenRepository.fields(screen) if f["control"] in ("date", "datetime")] if screen else []


def number_fields(screen: Optional[dict]) -> List[dict]:
    return [f for f in ScreenRepository.fields(screen)
            if f["control"] == "calculated" or (f["control"] == "text" and f.get("data_type") in ("integer", "decimal"))
            ] if screen else []


def _as_dt(v) -> Optional[datetime]:
    if isinstance(v, datetime):
        return v.replace(tzinfo=None) if v.tzinfo is None else _local_naive(v)
    if isinstance(v, str) and v:
        for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                return datetime.strptime(v[:19], fmt)
            except ValueError:
                pass
    return None


def duration_min(ts: TicketSet, r: dict) -> Optional[int]:
    """Minutes of one incident: the duration field if set, else end - start."""
    cfg, d = ts.cfg, r.get("data", {})
    if cfg.get("duration_key"):
        n = _num(d.get(cfg["duration_key"]))
        if n is not None:
            return int(round(n))
    a, b = _as_dt(d.get(cfg.get("start_key", ""))), _as_dt(d.get(cfg.get("end_key", "")))
    if a and b and b >= a:
        return int(round((b - a).total_seconds() / 60.0))
    return None


def _incident_query(ts: TicketSet, a: datetime, b: datetime) -> Dict:
    key = ts.cfg.get("start_key")
    if key and _field(ts.screen, key):
        return ts.q(**{"data." + key: {"$gte": _local_naive(a), "$lt": _local_naive(b)}})
    return ts.q(created_at={"$gte": a, "$lt": b})


def _incidents_in(ts: TicketSet, a: datetime, b: datetime, limit: int = 0) -> List[dict]:
    cur = ts.db.records.find(_incident_query(ts, a, b))
    key = ts.cfg.get("start_key")
    cur = cur.sort(("data." + key) if key else "created_at", 1)
    return list(cur.limit(limit) if limit else cur)


def _minutes(a: datetime, b: datetime) -> float:
    return max(1.0, (b - a).total_seconds() / 60.0)


def _pct(x: float) -> str:
    return "%.2f%%" % x


def _inc_kpis(db, ts: TicketSet, p: Dict, keys: List[str]) -> List[Dict]:
    allts = TicketSet(db, unfiltered(ts.cfg))
    word = {"monthly": "this month", "weekly": "this week"}.get(p["kind"], "this period")

    def stats(t, a, b):
        rows = _incidents_in(t, a, b)
        down = sum(duration_min(t, r) or 0 for r in rows)
        return len(rows), down, 100.0 - down * 100.0 / _minutes(a, b)

    cur, prev = stats(ts, p["start"], p["end"]), stats(ts, p["prev_start"], p["prev_end"])
    cur_all = prev_all = None
    if "avail_all" in keys:
        cur_all, prev_all = stats(allts, p["start"], p["end"]), stats(allts, p["prev_start"], p["prev_end"])
    vals = {"count": (str(cur[0]), str(prev[0])), "downtime": ("{:,}".format(cur[1]), "{:,}".format(prev[1])),
            "avail": (_pct(cur[2]), _pct(prev[2]))}
    if cur_all:
        vals["avail_all"] = (_pct(cur_all[2]), _pct(prev_all[2]))
    out = []
    for key, label, sub in INC_KPIS:
        if key in keys and key in vals:
            if key == "avail_all" and ts.filters:
                sub = "all %s" % (ts.parent["name"] if ts.parent else "incidents")
            elif key == "avail_all":
                sub = word
            elif key == "count":
                sub = word
            elif ts.filters:
                sub = ts.filter_text
            out.append({"key": key, "label": _cell(label), "sub": _cell(sub),
                        "value": _cell(vals[key][0]), "prev": _cell(vals[key][1])})
    return out


def _impact(ts: TicketSet, p: Dict, rows: List[dict], group_key: str) -> Dict:
    gf = _field(ts.screen, group_key)
    labels = _labels(gf)
    mins = Counter()
    for r in rows:
        m = duration_min(ts, r) or 0
        v = r.get("data", {}).get(gf["key"]) if gf else None
        for x in (v if isinstance(v, list) else [v]):
            mins[labels.get(x, str(x)) if x not in (None, "") else "Not set"] += m
    total = _minutes(p["start"], p["end"])
    body = [{"id": "d:" + k, "cells": [_cell(k), _cell("{:,}".format(v)), _cell(_pct(v * 100.0 / total))],
             "hidden": False, "manual": False} for k, v in sorted(mins.items(), key=lambda kv: (-kv[1], kv[0]))]
    return {"title": _cell("Impact by %s" % (gf["label"].lower() if gf else "entity")),
            "head": [_cell(gf["label"] if gf else "Entity"), _cell("Total impact duration (min)"), _cell("Impact %")],
            "rows": body, "totals": False, "kind": "small"}


def _group_label(ts: TicketSet, r: dict) -> str:
    gf = _field(ts.screen, ts.cfg.get("group_key", ""))
    if not gf:
        return "Not set"
    v = r.get("data", {}).get(gf["key"])
    v = v[0] if isinstance(v, list) and v else v
    return _labels(gf).get(v, str(v)) if v not in (None, "") else "Not set"


def _incident_table(ts: TicketSet, rows: List[dict], columns: List[str]) -> Dict:
    body = [{"id": "r:%s" % r["_id"], "record_id": str(r["_id"]), "screen_id": str(r["screen_id"]),
             "number": r.get("number", ""), "cells": [_cell(_cell_for(ts, r, k)) for k in columns], "note": "",
             "group": _group_label(ts, r), "hidden": False, "manual": False} for r in rows]
    return {"title": _cell(""), "head": [_cell(column_label(ts.screen, k)) for k in columns], "rows": body,
            "totals": False, "keys": columns, "kind": "list", "notes": False}


def incident_columns(screen: Optional[dict], cfg: Dict) -> List[str]:
    from . import roles

    cols = ["number", "title"]
    for f in roles.fields_like(screen, "entity") + roles.fields_like(screen, "category"):
        if f.get("options") and f["key"] not in cols and len(cols) < 5:
            cols.append(f["key"])
    cols += [k for k in (cfg.get("start_key"), cfg.get("end_key")) if k]
    return cols + ["duration"]


# ------------------------------------------------------------------ tickets tally
def _tally_label(label: str) -> str:
    m = re.match(r"\s*(P\d)\b", label or "", re.I)
    return m.group(1).upper() if m else (label or "Not set").strip()


def tally_sources(db, cfg: Dict) -> List[Tuple[TicketSet, Optional[dict]]]:
    out = []
    for src in cfg.get("sources") or []:
        ts = TicketSet(db, {"parent_id": src.get("parent_id")})
        if ts.ok:
            out.append((ts, _field(ts.screen, src.get("field_key", ""))))
    return out


def _tally(db, cfg: Dict, p: Dict) -> Dict:
    basis = cfg.get("tally_basis") or "new"
    cols, counts = [], []
    for ts, f in tally_sources(db, cfg):
        if basis == "open":
            q = ts.open_at(p["end"])
        elif basis == "closed":
            q = ts.q(closed_at={"$gte": p["start"], "$lt": p["end"]})
        else:
            q = ts.q(created_at={"$gte": p["start"], "$lt": p["end"]})
        labels = _labels(f)
        c = Counter()
        if f:
            for v, n in _count_by(ts, q, f).items():
                c[_tally_label(labels.get(v, str(v)))] += n
            missing = ts.count(q) - sum(c.values())
            if missing > 0:
                c["Not set"] += missing
        else:
            c["All"] = ts.count(q)
        cols.append(ts.parent["name"])
        counts.append(c)
    names = sorted({k for c in counts for k in c}, key=lambda k: (k in ("Not set", "All"), k))
    body = [{"id": "d:" + n, "cells": [_cell(n)] + [_cell(c.get(n, 0) or "") for c in counts]
             + [_cell(sum(c.get(n, 0) for c in counts))], "hidden": False, "manual": False} for n in names]
    first = next((f for _, f in tally_sources(db, cfg) if f), None)
    return {"title": _cell(""), "head": [_cell(first["label"] if first else "Priority")] + [_cell(x) for x in cols]
            + [_cell("Grand total")], "rows": body, "totals": True, "numeric_from": 1, "kind": "small"}


# ------------------------------------------------------------------ status grid (manual)
def grid_columns(p: Dict, by: str = "auto") -> List[str]:
    """One column per week (Monday to Sunday, cut at the period's edges) or per day."""
    first = timefmt.to_local(p["start"]).date()
    last = timefmt.to_local(p["end"] - timedelta(seconds=1)).date()
    if by == "auto":
        by = "day" if (last - first).days < 7 else "week"
    out, d = [], first
    while d <= last and len(out) < 62:
        if by == "day":
            out.append(d.strftime("%a %d %b"))
            d += timedelta(days=1)
            continue
        end = min(last, d + timedelta(days=6 - d.weekday()))
        out.append(d.strftime("%d %b") if end == d else
                   ("%s–%s" % (d.strftime("%d"), end.strftime("%d %b")) if end.month == d.month
                    else "%s–%s" % (d.strftime("%d %b"), end.strftime("%d %b"))))
        d = end + timedelta(days=1)
    return out


def grid_states(cfg: Dict) -> List[str]:
    states = [x.strip() for x in (cfg.get("grid_states") or DEFAULT_STATES).split(",") if x.strip()]
    return states[:6] or ["OK"]


def grid_fixed(cfg: Dict) -> List[str]:
    cols = [x.strip() for x in (cfg.get("grid_cols") or "Name").split(",") if x.strip()]
    return cols[:4] or ["Name"]


def _grid(cfg: Dict, p: Dict) -> Dict:
    fixed, states, periods = grid_fixed(cfg), grid_states(cfg), grid_columns(p, cfg.get("grid_by") or "auto")
    rows = []
    for gr in cfg.get("grid_rows") or []:
        cells = list(gr.get("cells") or [])[:len(fixed)]
        cells += [""] * (len(fixed) - len(cells))
        rows.append({"id": gr["id"], "cells": [_cell(c) for c in cells] + [_cell(states[0]) for _ in periods],
                     "hidden": False, "manual": False})
    return {"title": _cell(cfg.get("grid_title") or ""), "head": [_cell(h) for h in fixed + periods], "rows": rows,
            "totals": False, "kind": "grid", "status_from": len(fixed), "states": states}


def sync_grid(section_doc: Dict) -> None:
    """A status grid's rows live in its settings, so the next report (and the template) has them."""
    if section_doc.get("type") != "grid":
        return
    t = (section_doc.get("content") or {}).get("tables", {}).get("grid")
    if not t:
        return
    n = t.get("status_from", 1)
    rows = []
    for r in t["rows"]:
        for c in r["cells"][:n]:
            c["data"] = c["value"]
        r["manual"], r["gone"] = False, False
        rows.append({"id": r["id"], "cells": [c["value"] for c in r["cells"][:n]]})
    section_doc["config"]["grid_rows"] = rows
    section_doc["config"]["grid_title"] = t["title"]["value"]


def state_colour(t: Dict, value: str) -> str:
    states = [x.lower() for x in t.get("states") or []]
    i = states.index(value.lower()) if value and value.lower() in states else -1
    return STATE_COLOURS[i] if 0 <= i < len(STATE_COLOURS) else "#8592a6"


def table_kind(name: str, t: Dict) -> str:
    return t.get("kind") or ("list" if name == "tickets" else "small")


def table_notes(name: str, t: Dict) -> bool:
    return t.get("notes", table_kind(name, t) == "list")



def default_config(db, type_: str, parent_id=None, filter_key: str = "", filter_value: str = "") -> Dict:
    cfg = {"parent_id": str(parent_id) if parent_id else "", "filter_key": filter_key, "filter_value": filter_value,
           "group_key": "", "category_key": "", "series_key": "", "columns": [], "top_n": 3, "periods": 3,
           "kpis": list(DEFAULT_KPIS.get(type_, [])), "show_age": True, "show_top_new": True,
           "show_top_res": True, "show_notes": type_ == "text", "count_key": "", "count_basis": "active"}
    if type_ == "grid":
        cfg.update(parent_id="", grid_cols="Server Category, Server, IP", grid_states=DEFAULT_STATES,
                   grid_by="auto", grid_rows=[], grid_title="Health status")
        return cfg
    if type_ == "tally":
        cfg.update(parent_id="", tally_basis="new", sources=_default_sources(db, parent_id))
        return cfg
    ts = TicketSet(db, cfg) if parent_id else None
    if ts and ts.ok:
        from . import roles

        ent, cat = roles.field(ts.screen, "entity"), roles.field(ts.screen, "category")
        cfg["group_key"] = ent["key"] if ent and ent.get("options") else ""
        cfg["category_key"] = cat["key"] if cat and cat.get("options") else ""
        cfg["series_key"] = cfg["category_key"] or cfg["group_key"]
        cfg["columns"] = ticket_columns(ts.screen)
        if type_ == "incidents":
            dates = date_fields(ts.screen)
            start = roles.field(ts.screen, "start", among=dates)
            cfg["start_key"] = start["key"] if start else ""
            end = roles.field(ts.screen, "end", among=[f for f in dates if f["key"] != cfg["start_key"]])
            cfg["end_key"] = end["key"] if end else ""
            dur = roles.field(ts.screen, "duration", among=number_fields(ts.screen),
                              allowed=tuple({f["control"] for f in number_fields(ts.screen)}) or ("calculated",))
            cfg["duration_key"] = dur["key"] if dur else ""
            cfg["columns"] = incident_columns(ts.screen, cfg)
    return cfg


def _priority_field(screen: Optional[dict]) -> Optional[dict]:
    from . import roles

    f = roles.field(screen, "priority")
    return f if f and f.get("options") else None


def _default_sources(db, parent_id=None) -> List[Dict]:
    """Ticket types with a priority / severity field, the chosen one first."""
    from .menus import MenuRepository

    parents = [p for p in MenuRepository(db).parents() if p.get("active", True)]
    parents.sort(key=lambda p: str(p["_id"]) != str(parent_id or ""))
    out = []
    for p in parents:
        f = _priority_field(main_screen(screens_of(db, p["_id"])))
        if f or str(p["_id"]) == str(parent_id or ""):
            out.append({"parent_id": str(p["_id"]), "field_key": f["key"] if f else ""})
        if len(out) >= 2:
            break
    return out


def fill(db, section: Dict, p: Dict) -> Dict:
    """What the data says for one section (a fresh copy, nothing edited)."""
    cfg = section["config"]
    out: Dict = {"kpis": [], "tables": {}, "chart": None}
    if section["type"] == QUERY_TYPE:     # its rows come from its query (rerun_section)
        return copy.deepcopy(section.get("content") or out)
    if section["type"] == "text":
        return out
    if section["type"] == "grid":
        out["tables"]["grid"] = _grid(cfg, p)
        return out
    if section["type"] == "tally":
        out["tables"]["tally"] = _tally(db, cfg, p)
        return out
    ts = TicketSet(db, cfg)
    if not ts.ok:
        return out
    if section["type"] == "incidents":
        out["kpis"] = _inc_kpis(db, ts, p, cfg.get("kpis") or [])
    else:
        out["kpis"] = _kpis(ts, p, cfg.get("kpis") or [])
    if cfg.get("count_key"):
        out["kpis"] += _count_tiles(ts, p, cfg["count_key"], cfg.get("count_basis") or "active")
    if section["type"] == "summary":
        if cfg.get("show_age", True):
            out["tables"]["age"] = _age_table(ts, p, cfg.get("group_key", ""))
        if cfg.get("show_top_new", True):
            out["tables"]["top_new"] = _top(ts, p, cfg.get("category_key", ""), False, int(cfg.get("top_n") or 3))
        if cfg.get("show_top_res", True):
            out["tables"]["top_res"] = _top(ts, p, cfg.get("category_key", ""), True, int(cfg.get("top_n") or 3))
    if section["type"] == "tickets" or section["type"] in ("summary", "chart") and cfg.get("show_list", True):
        out["tables"]["tickets"] = _tickets(ts, p, cfg.get("columns") or ticket_columns(ts.screen),
                                            cfg.get("kpis") or [], cfg.get("counted_col", True))
    if section["type"] == "incidents":
        rows = _incidents_in(ts, p["start"], p["end"])
        if cfg.get("show_impact", True):
            out["tables"]["impact"] = _impact(ts, p, rows, cfg.get("group_key", ""))
        out["tables"]["incidents"] = _incident_table(ts, rows[:MAX_INCIDENTS],
                                                     cfg.get("columns") or incident_columns(ts.screen, cfg))
    elif section["type"] == "chart":
        out["chart"] = _chart(ts, p, cfg.get("series_key", ""), max(1, min(12, int(cfg.get("periods") or 3))))
    return out


# ------------------------------------------------------------------ merging (refresh keeps edits)
def _edited(c: Optional[Dict]) -> bool:
    return bool(c) and c.get("value") != c.get("data")


def _merge_cell(old: Optional[Dict], new: Dict) -> Dict:
    if old and _edited(old):
        return {"value": old["value"], "data": new["data"]}
    return dict(new)


def _merge_rows(old_rows: List[Dict], new_rows: List[Dict]) -> List[Dict]:
    old_by = {r["id"]: r for r in old_rows}
    out = []
    seen = set()
    for r in new_rows:
        o = old_by.get(r["id"])
        if o:
            cells = [_merge_cell(o["cells"][i] if i < len(o["cells"]) else None, c) for i, c in enumerate(r["cells"])]
            r = dict(r, cells=cells, hidden=o.get("hidden", False), note=o.get("note", r.get("note", "")))
        out.append(r)
        seen.add(r["id"])
    # rows no longer in the data: keep manual ones and ones someone wrote in
    for o in old_rows:
        if o["id"] in seen:
            continue
        if o.get("manual") or o.get("note") or any(_edited(c) for c in o["cells"]):
            out.append(dict(o, gone=not o.get("manual")))
    # keep the order people chose: old order first, new rows after
    order = {r["id"]: i for i, r in enumerate(old_rows)}
    pos = {r["id"]: n for n, r in enumerate(out)}
    return sorted(out, key=lambda r: order.get(r["id"], len(order) + pos[r["id"]]))


def _merge_table(old: Optional[Dict], new: Dict) -> Dict:
    if not old:
        return new
    head = [_merge_cell(old["head"][i] if i < len(old.get("head", [])) and len(old["head"]) == len(new["head"])
                        else None, h) for i, h in enumerate(new["head"])]
    rows = new["rows"] if old.get("keys") != new.get("keys") and new.get("keys") is not None else \
        _merge_rows(old.get("rows", []), new["rows"])
    if old.get("keys") != new.get("keys") and new.get("keys") is not None:  # columns changed: keep notes
        notes = {r["id"]: r.get("note", "") for r in old.get("rows", [])}
        rows = [dict(r, note=notes.get(r["id"], "")) for r in rows]
    return dict(new, title=_merge_cell(old.get("title"), new["title"]), head=head, rows=rows)


def merge(old: Dict, new: Dict) -> Dict:
    """New data with every hand edit of `old` kept."""
    kp = {k["key"]: k for k in old.get("kpis", [])}
    kpis = []
    for k in new.get("kpis", []):
        o = kp.get(k["key"])
        kpis.append({"key": k["key"], "hidden": bool(o and o.get("hidden")),
                     **{f: _merge_cell(o.get(f) if o else None, k[f]) for f in ("label", "sub", "value", "prev")}})
    tables = {name: _merge_table(old.get("tables", {}).get(name), t) for name, t in new.get("tables", {}).items()}
    chart = new.get("chart")
    oc = old.get("chart")
    if chart and oc:
        os_ = {s["id"]: s for s in oc.get("series", [])}
        series = []
        same_periods = [p["data"] for p in oc.get("periods", [])] == [p["data"] for p in chart["periods"]]
        for s in chart["series"]:
            o = os_.get(s["id"])
            if o:
                vals = [_merge_cell(o["values"][i] if same_periods and i < len(o["values"]) else None, v)
                        for i, v in enumerate(s["values"])]
                s = dict(s, name=_merge_cell(o["name"], s["name"]), values=vals, hidden=o.get("hidden", False))
            series.append(s)
        for o in oc.get("series", []):
            if o.get("manual") and same_periods:
                series.append(o)
        chart = dict(chart, title=_merge_cell(oc.get("title"), chart["title"]),
                     periods=[_merge_cell(oc["periods"][i] if same_periods else None, p) for i, p in enumerate(chart["periods"])],
                     series=series, type=oc.get("type", chart["type"]), show_values=oc.get("show_values", True))
    return {"kpis": kpis, "tables": tables, "chart": chart}


def recount(table: Dict) -> None:
    """Totals column and row of an age table, from the cells as edited."""
    if not table or not table.get("totals"):
        return
    start = table.get("numeric_from", 1)
    for r in table["rows"]:
        nums = [_num(c["value"]) for c in r["cells"][start:-1]]
        r["cells"][-1]["value"] = str(sum(n for n in nums if n is not None))


def totals_row(table: Dict) -> List[str]:
    start = table.get("numeric_from", 1)
    n = len(table["head"])
    sums = [0] * n
    for r in table["rows"]:
        if r.get("hidden"):
            continue
        for i in range(start, n):
            v = _num(r["cells"][i]["value"]) if i < len(r["cells"]) else None
            sums[i] += v or 0
    return ["Grand total"] + [str(s) for s in sums[1:]]


def _num(v) -> Optional[float]:
    try:
        x = float(str(v).replace(",", "").strip())
        return int(x) if x.is_integer() else x
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ reports
def _next_ref(db) -> str:
    local = timefmt.now_local()
    doc = db.counters.find_one_and_update(
        {"screen_id": None, "field": "report_builder_no", "period": local.strftime("%Y-%m")},
        {"$inc": {"seq": 1}}, upsert=True, return_document=ReturnDocument.AFTER)
    return "RP-%s-%03d" % (local.strftime("%m-%y"), doc["seq"])


def new_section(db, type_: str, title: str, cfg: Dict) -> Dict:
    if type_ not in dict(TYPES):
        raise BuilderError("Pick a section type.")
    return {"id": new_id(), "type": type_, "title": {"value": title, "data": title}, "config": cfg,
            "notes": "", "notes_title": "Highlights" if type_ == "chart" else "Notes",
            "hidden": False, "rev": 0, "content": {"kpis": [], "tables": {}, "chart": None},
            "state": "todo", "owner": "", "edited_by": "", "edited_at": None, "final": None}


# ------------------------------------------------------------------ the fixed layout (skeleton)
STATES = [("todo", "Not started"), ("working", "In progress"), ("generated", "Generated")]


def _parent_like(parents: List[dict], acronym: str, rx: str) -> Optional[dict]:
    for p in parents:
        if (p.get("acronym") or "").upper() == acronym:
            return p
    return next((p for p in parents if re.search(rx, p.get("name", ""), re.I)), None)


def _opt_values(field: Optional[dict], rx: str) -> List[str]:
    return [o["value"] for o in (field or {}).get("options", []) if re.search(rx, o["label"], re.I)]


def _with_filters(db, cfg: Dict, wanted: List[Tuple[str, str, str]]) -> Dict:
    """wanted = [(field label regex, op, option label regex)]; filters whose field or values
    are not found are left out (a Super Admin sets them on the layout)."""
    ts = TicketSet(db, cfg)
    out = []
    for frx, op, vrx in wanted:
        f = next((x for x in option_fields(ts.screen) if re.search(frx, x["label"], re.I)), None)
        vals = _opt_values(f, vrx)
        if f and vals:
            out.append({"key": f["key"], "op": op, "values": vals})
    cfg["filters"] = out
    return cfg


ENTITY = r"entity"
SEVERITY = r"priority|severity"
DV = r"^\s*(dv|digital\s*vault)\b"


def default_layout(db) -> List[Dict]:
    """The report's sections as in the monthly deck: customer tickets, problems by entity, DDA
    dashboard, incidents and availability, tally, HSM and releases."""
    from .menus import MenuRepository

    parents = [p for p in MenuRepository(db).parents() if p.get("active", True)]
    cus = _parent_like(parents, "CUS", r"customer")
    prb = _parent_like(parents, "PRB", r"problem")
    inc = _parent_like(parents, "INC", r"incident")
    com = _parent_like(parents, "COM", r"hsm|comp")
    rel = _parent_like(parents, "RM", r"release")

    def sec(type_, title, parent, filters=(), **extra):
        cfg = default_config(db, type_, parent["_id"] if parent else None)
        if parent and filters:
            _with_filters(db, cfg, list(filters))
        cfg.update(extra)
        return new_section(db, type_, title, cfg)

    out = [
        sec("summary", "Customer tickets", cus, kpis=["open", "new", "closed"], show_notes=False),
        sec("tickets", "Problem tickets – Issuers", prb, [(ENTITY, "is", r"issuer")]),
        sec("tickets", "Problem tickets – Service Providers", prb, [(ENTITY, "is", r"service\s*provider|^sp\b")],
            kpis=["open", "new", "resolved", "closed"]),
        sec("chart", "Operations dashboard – DDA", inc, [(ENTITY, "is", r"\bdda\b")]),
        sec("tickets", "Active problems – DDA", prb, [(ENTITY, "is", r"\bdda\b")], kpis=["open", "new"]),
        sec("incidents", "DTP system incidents (P1/P2) – DV", inc, [(ENTITY, "is", DV)]),
        sec("incidents", "DTP partner system major incidents (P1)", inc,
            [(SEVERITY, "is", r"^\s*p1\b"), (ENTITY, "not", DV)]),
        sec("incidents", "DTP partner system major incidents (P2)", inc,
            [(SEVERITY, "is", r"^\s*p2\b"), (ENTITY, "not", DV)]),
        sec("tally", "Tickets tally", inc),
        sec("grid", "Operations dashboard – HSM", None),
        sec("tickets", "HSM activities and issues", com, kpis=["open", "new", "closed"]),
        sec("tickets", "Monthly release summary", rel, kpis=[]),
    ]
    if rel:
        ts = TicketSet(db, out[-1]["config"])
        f = next((x for x in option_fields(ts.screen) if re.search(r"type", x["label"], re.I)), None)
        if f:
            out[-1]["config"].update(count_key=f["key"], count_basis="active")
    if inc:   # tally: incidents and customer tickets by priority
        out[8]["config"]["sources"] = [x for x in _default_sources(db, inc["_id"])
                                       if x["parent_id"] in (str(inc["_id"]), str(cus["_id"]) if cus else "")] \
            or out[8]["config"]["sources"]
    for s_ in out:
        s_["config"]["show_notes"] = s_["type"] in ("chart", "text") or s_["config"].get("show_notes", False)
    return out


def get_layout(db) -> dict:
    """The layout document: the fixed sections every new report starts with. Super Admins edit
    it like a report (sections, order, settings); it is filled with last month's data as a preview."""
    doc = db.rb_reports.find_one({"layout": True})
    if doc and doc.get("needs_fill"):      # after reset-for-golive: preview numbers from live data
        p = stored_period(doc)
        for x in doc["sections"]:
            x["content"] = fill(db, x, p)
        db.rb_reports.update_one({"_id": doc["_id"]}, {"$set": {"sections": doc["sections"]},
                                                       "$unset": {"needs_fill": ""}})
        doc.pop("needs_fill", None)
    if doc:
        return doc
    tpl = db.settings.find_one({"_id": "report_builder_template"})
    if tpl and tpl.get("sections"):
        secs = [new_section(db, x["type"], x["title"], dict(x["config"])) for x in tpl["sections"]]
    else:
        secs = default_layout(db)
    p = period("monthly")
    for x in secs:
        x["content"] = fill(db, x, p)
    now = utcnow()
    doc = {"layout": True, "ref": "LAYOUT", "title": "Report layout", "kind": "monthly", "period": _period_doc(p),
           "sections": secs, "state": "layout", "version": 1, "created_by": "system", "created_at": now,
           "updated_by": "system", "updated_at": now, "editors": []}
    doc["_id"] = db.rb_reports.insert_one(doc).inserted_id
    return doc


def layout_sections(db) -> List[Dict]:
    """Fresh copies of the layout's sections for a new report (settings and grid rows, no edits)."""
    out = []
    for x in get_layout(db)["sections"]:
        s = new_section(db, x["type"], x["title"]["value"], dict(x["config"]))
        s["layout_id"] = x["id"]
        out.append(s)
    return out


def sync_layout_grid(db, report: dict, s: Dict) -> None:
    """Rows typed into a report's status grid (servers) go to the layout too, so the next
    report starts with them."""
    if report.get("layout") or s.get("type") != "grid" or not s.get("layout_id"):
        return
    db.rb_reports.update_one({"layout": True, "sections.id": s["layout_id"]},
                             {"$set": {"sections.$.config.grid_rows": s["config"].get("grid_rows", []),
                                       "sections.$.config.grid_title": s["config"].get("grid_title", "")}})


# ------------------------------------------------------------------ reports
def range_key(p: Dict) -> str:
    return "%s|%s" % (p["start"].isoformat(), p["end"].isoformat())


def for_period(db, p: Dict) -> Optional[dict]:
    return db.rb_reports.find_one({"range_key": range_key(p)})


def create(db, kind: str, p: Dict, by: str, sections: Optional[List[Dict]] = None, title: str = "") -> dict:
    """One report per time range: if it exists, that one is returned (with "existing": True)."""
    from pymongo.errors import DuplicateKeyError

    old = for_period(db, p)
    if old:
        old["existing"] = True
        return old
    secs = sections if sections is not None else []
    for s in secs:
        s["content"] = fill(db, s, p)
    name = title.strip() or "%s report · %s" % (dict(KINDS)[kind].replace(" range", ""), p["label"])
    now = utcnow()
    doc = {"ref": _next_ref(db), "title": name[:160], "kind": kind, "period": _period_doc(p), "sections": secs,
           "range_key": range_key(p), "state": "draft", "version": 1, "created_by": by, "created_at": now,
           "updated_by": by, "updated_at": now, "editors": [by], "finals": [], "data_at": now}
    try:
        doc["_id"] = db.rb_reports.insert_one(doc).inserted_id
    except DuplicateKeyError:
        old = for_period(db, p)
        old["existing"] = True
        return old
    for s in secs:
        _snapshot(db, doc, s, by, "Built from data")
    if sections is None:   # each ticket type starts from its saved template, run for this period
        for k in children(db):
            if child_template(db, str(k["_id"])):
                apply_child_template(db, doc, str(k["_id"]), by)
    return doc


def get(db, report_id) -> Optional[dict]:
    from .util import oid

    return db.rb_reports.find_one({"_id": oid(report_id) if isinstance(report_id, str) else report_id})


def section(report: dict, sid: str) -> Optional[dict]:
    return next((s for s in report["sections"] if s["id"] == sid), None)


def _snapshot(db, report: dict, s: Dict, by: str, what: str) -> None:
    keep = {k: v for k, v in s.items() if k != "final"}
    db.rb_versions.insert_one({"report_id": report["_id"], "sid": s["id"], "rev": s.get("rev", 0), "at": utcnow(),
                               "by": by, "what": what[:200], "section": keep})
    old = list(db.rb_versions.find({"report_id": report["_id"], "sid": s["id"]}, {"_id": 1})
               .sort("rev", -1).skip(KEEP_VERSIONS))
    if old:
        db.rb_versions.delete_many({"_id": {"$in": [o["_id"] for o in old]}})


def store_section(db, report: dict, s: Dict, by: str, what: str, expect_rev: Optional[int] = None,
                  touch: bool = True) -> Dict:
    """Save one section as its next revision. Other sections are not touched, so people can work
    on different sections at the same time. With expect_rev, refuse when someone else saved this
    section in between."""
    cur = expect_rev if expect_rev is not None else s.get("rev", 0)
    s["rev"] = cur + 1
    if touch:
        s["edited_by"], s["edited_at"] = by, utcnow()
        if not s.get("owner") and not report.get("layout"):
            s["owner"] = by
        if s.get("state", "todo") != "working" and not report.get("layout"):
            s["state"] = "working"
    res = db.rb_reports.update_one(
        {"_id": report["_id"], "sections": {"$elemMatch": {"id": s["id"], "rev": cur}}},
        {"$set": {"sections.$": s, "updated_by": by, "updated_at": utcnow(), "state": _report_state_after(report, s)},
         "$addToSet": {"editors": by}})
    if not res.matched_count:
        s["rev"] = cur
        raise BuilderError("Someone else saved this section while you were editing. Your changes were not "
                           "saved: open it again to see the latest version.")
    _snapshot(db, report, s, by, what)
    return s


def _report_state_after(report: dict, changed: Dict) -> str:
    if report.get("layout"):
        return "layout"
    secs = [changed if x["id"] == changed["id"] else x for x in report["sections"]]
    return "complete" if all(x.get("state") == "generated" for x in secs if not x.get("hidden")) else "draft"


def store_structure(db, report: dict, by: str, expect_version: Optional[int] = None) -> dict:
    """Save the list of sections and the title (the layout's structure, a report's title)."""
    q = {"_id": report["_id"]}
    if expect_version is not None:
        q["version"] = expect_version
    nxt = (expect_version if expect_version is not None else report["version"]) + 1
    res = db.rb_reports.update_one(q, {"$set": {"sections": report["sections"], "title": report["title"],
                                                "version": nxt, "updated_by": by, "updated_at": utcnow()}})
    if not res.matched_count:
        raise BuilderError("Someone else changed this page while you were editing. Open it again.")
    report["version"] = nxt
    return report


def set_title(db, report: dict, title: str, by: str) -> None:
    report["title"] = title.strip()[:160] or report["title"]
    db.rb_reports.update_one({"_id": report["_id"]}, {"$set": {"title": report["title"], "updated_by": by,
                                                               "updated_at": utcnow()}})


def refresh_section(db, report: dict, s: Dict, by: str, expect_rev: Optional[int] = None) -> Dict:
    if s.get("type") == QUERY_TYPE:
        refresh_query_rows(db, s, stored_period(report))
        return store_section(db, report, s, by, "Refreshed from data", expect_rev, touch=False)
    s["content"] = merge(s.get("content") or {}, fill(db, s, stored_period(report)))
    return store_section(db, report, s, by, "Refreshed from data", expect_rev, touch=False)


def refresh(db, report: dict, by: str) -> int:
    """Refresh every section from data (edits kept). Returns how many sections were refreshed."""
    n = 0
    for s in report["sections"]:
        try:
            refresh_section(db, report, s, by)
            n += 1
        except BuilderError:
            pass
    db.rb_reports.update_one({"_id": report["_id"]}, {"$set": {"data_at": utcnow()}})
    return n


def generate_section(db, report: dict, s: Dict, by: str, expect_rev: Optional[int] = None) -> Dict:
    """The section's own "generate": its current draft becomes the version the report shows."""
    n = ((s.get("final") or {}).get("n") or 0) + 1
    s["final"] = {"n": n, "at": utcnow(), "by": by, "rev": (expect_rev if expect_rev is not None else s.get("rev", 0)) + 1,
                  "title": s["title"], "content": s.get("content"), "notes": s.get("notes", ""),
                  "notes_title": s.get("notes_title", ""), "hidden": s.get("hidden", False)}
    s["state"] = "generated"
    s["edited_by"], s["edited_at"] = by, utcnow()
    if not s.get("owner"):
        s["owner"] = by
    return store_section(db, report, s, by, "Generated (version %d)" % n, expect_rev, touch=False)


def set_owner(db, report: dict, s: Dict, owner: str, by: str, expect_rev: Optional[int] = None) -> Dict:
    s["owner"] = owner
    return store_section(db, report, s, by, "Owner: %s" % (owner or "nobody"), expect_rev, touch=False)


def changed_since_generated(s: Dict) -> bool:
    f = s.get("final")
    return bool(f) and f.get("rev") != s.get("rev")


def for_output(s: Dict) -> Dict:
    """A section as View / PDF show it: without its notes when "Include notes" is off."""
    if s.get("include_notes", True):
        return s
    c = copy.deepcopy(s.get("content") or {})
    for t in (c.get("tables") or {}).values():
        t["notes"] = False
    return dict(s, content=c, notes="")


def compiled(report: dict) -> dict:
    """The whole report from its sections: a generated section shows its generated version, the
    others their current draft."""
    secs = []
    for s in report["sections"]:
        f = s.get("final")
        if f:
            secs.append(for_output(dict(s, title=f["title"], content=f["content"], notes=f.get("notes", ""),
                                        notes_title=f.get("notes_title", ""), hidden=f.get("hidden", False))))
        else:
            secs.append(for_output(s))
    return dict(report, sections=secs)


def progress(report: dict) -> Dict:
    secs = [s for s in report.get("sections", []) if not s.get("hidden")]
    c = Counter(s.get("state", "todo") for s in secs)
    return {"total": len(secs), "generated": c.get("generated", 0), "working": c.get("working", 0),
            "todo": c.get("todo", 0)}


def section_versions(db, report_id, sid: str) -> List[dict]:
    return list(db.rb_versions.find({"report_id": report_id, "sid": sid}, {"section": 0})
                .sort("rev", -1).limit(KEEP_VERSIONS))


def section_version(db, report_id, sid: str, rev: int) -> Optional[dict]:
    return db.rb_versions.find_one({"report_id": report_id, "sid": sid, "rev": rev})


def restore_section(db, report: dict, s: Dict, rev: int, by: str) -> Dict:
    v = section_version(db, report["_id"], s["id"], rev)
    if not v:
        raise BuilderError("That version is no longer kept.")
    old = v["section"]
    for k in ("title", "content", "notes", "notes_title", "hidden"):
        s[k] = old.get(k, s.get(k))
    return store_section(db, report, s, by, "Restored version %d" % rev)


def list_reports(db, q: str = "", kind: str = "", state: str = "", limit: int = 200,
                 since=None, until=None) -> List[dict]:
    query: Dict = {"layout": {"$ne": True}}
    if since is not None and until is not None:
        query["updated_at"] = {"$gte": since, "$lt": until}
    if kind in dict(KINDS):
        query["kind"] = kind
    if state in ("draft", "complete"):
        query["state"] = state
    if q.strip():
        rx = re.compile(re.escape(q.strip()), re.I)
        query["$or"] = [{"title": rx}, {"ref": rx}, {"period.label": rx}]
    return list(db.rb_reports.find(query).sort("updated_at", -1).limit(limit))


def can_delete(report: dict, user) -> bool:
    """Draft reports: anyone who can build reports. Complete ones: only a Super Admin."""
    from .rbac import is_super_admin

    if report.get("layout"):
        return False
    return report.get("state") != "complete" or is_super_admin(user)


# ------------------------------------------------------------------ editing one section from a form
def _take(form, name: str, cell: Dict) -> None:
    if name in form:
        cell["value"] = (form.get(name) or "").strip()[:4000]


def apply_form(section_doc: Dict, form) -> None:
    """Copy the edited values of the section page into the section."""
    s = section_doc
    _take(form, "title", s["title"])
    if "notes" in form:
        s["notes"] = (form.get("notes") or "")[:20000]
    if "notes_title" in form:
        s["notes_title"] = (form.get("notes_title") or "").strip()[:120]
    s["hidden"] = form.get("hidden_section") == "1"
    if "include_notes_shown" in form:
        s["include_notes"] = form.get("include_notes") == "1"
    c = s.get("content") or {}
    for i, k in enumerate(c.get("kpis", [])):
        for f in ("label", "sub", "value", "prev"):
            _take(form, "k%d_%s" % (i, f), k[f])
        k["hidden"] = form.get("k%d_hide" % i) == "1"
    for name, t in (c.get("tables") or {}).items():
        _take(form, "t_%s_title" % name, t["title"])
        for j, h in enumerate(t["head"]):
            _take(form, "t_%s_h%d" % (name, j), h)
        for ri, r in enumerate(t["rows"]):
            pre = "t_%s_r%d" % (name, ri)
            for j, cell in enumerate(r["cells"]):
                _take(form, "%s_c%d" % (pre, j), cell)
            if pre + "_note" in form:
                r["note"] = (form.get(pre + "_note") or "")[:20000]
            r["hidden"] = form.get(pre + "_hide") == "1"
        order = form.get("t_%s_order" % name)
        if order:
            idx = [int(x) for x in order.split(",") if x.isdigit() and int(x) < len(t["rows"])]
            if sorted(idx) == list(range(len(t["rows"]))):
                t["rows"] = [t["rows"][i] for i in idx]
        recount(t)
    ch = c.get("chart")
    if ch:
        _take(form, "ch_title", ch["title"])
        for j, pc in enumerate(ch["periods"]):
            _take(form, "ch_p%d" % j, pc)
        for si, sr in enumerate(ch["series"]):
            _take(form, "ch_s%d_name" % si, sr["name"])
            for j, v in enumerate(sr["values"]):
                _take(form, "ch_s%d_v%d" % (si, j), v)
            sr["hidden"] = form.get("ch_s%d_hide" % si) == "1"
        if form.get("ch_type") in dict(CHART_TYPES):
            ch["type"] = form.get("ch_type")
        if "ch_type" in form:
            ch["show_values"] = form.get("ch_values") == "1"
    sync_grid(s)


def add_row(section_doc: Dict, table: str) -> None:
    t = (section_doc.get("content") or {}).get("tables", {}).get(table)
    if not t:
        raise BuilderError("That table is not in this section.")
    n = len(t["head"])
    if t.get("kind") == "grid":
        k = t.get("status_from", 1)
        first = (t.get("states") or ["OK"])[0]
        t["rows"].append({"id": "g:" + new_id(), "cells": [{"value": "", "data": ""} for _ in range(k)]
                          + [{"value": first, "data": first} for _ in range(n - k)], "hidden": False, "manual": False})
        sync_grid(section_doc)
        return
    t["rows"].append({"id": "m:" + new_id(), "cells": [{"value": "", "data": ""} for _ in range(n)],
                      "note": "", "hidden": False, "manual": True})


# ------------------------------------------------------------------ find tickets by a query
MAX_FIND = 500
MAX_CONDITIONS = 5


def find_options(db, section_doc: Dict) -> Dict:
    """What the query page offers for a section: date fields, option fields (A to Z), columns."""
    ts = TicketSet(db, unfiltered(section_doc["config"]))
    dates = [("created", "Date created"), ("closed", "Date closed")] + \
        sorted([(f["key"], f["label"]) for f in date_fields(ts.screen)], key=lambda kv: kv[1].lower())
    opts = sorted(option_fields(ts.screen), key=lambda f: f["label"].lower())
    return {"ts": ts, "dates": dates, "fields": opts, "columns": column_choices(db, section_doc)}


def _local_day(text: str) -> Optional[date]:
    try:
        return datetime.strptime((text or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def find_query(db, section_doc: Dict, args, p: Dict, rng: Optional[Tuple[date, date]] = None) -> Tuple[Dict, Dict]:
    """The query (Mongo) and the cleaned spec from the query page's fields:
    date_key, from, to (required; default = report period), c{i}_key, c{i}_op_<key>, c{i}_v_<key>.
    With rng, the date range is fixed (a child's single time range)."""
    o = find_options(db, section_doc)
    ts = o["ts"]
    if not ts.ok:
        raise BuilderError("This section has no ticket type.")
    dkeys = dict(o["dates"])
    spec: Dict = {"date_key": args.get("date_key") if args.get("date_key") in dkeys else "created"}
    first, last = (rng if rng else (_local_day(args.get("from", "")), _local_day(args.get("to", ""))))
    spec["from"] = first or p["first"]
    spec["to"] = last or p["last"]
    if spec["to"] < spec["from"]:
        raise BuilderError("The date range ends before it starts.")
    a, b = _start(spec["from"]), _start(spec["to"] + timedelta(days=1))
    if spec["date_key"] == "created":
        q = ts.q(created_at={"$gte": a, "$lt": b})
    elif spec["date_key"] == "closed":
        q = ts.q(closed_at={"$gte": a, "$lt": b})
    else:
        q = ts.q(**{"data." + spec["date_key"]: {"$gte": _local_naive(a), "$lt": _local_naive(b)}})
    fields = {f["key"]: f for f in o["fields"]}
    spec["conditions"] = []
    for i in range(MAX_CONDITIONS):
        key = args.get("c%d_key" % i) or ""
        if key not in fields:
            continue
        allowed = {x["value"] for x in fields[key].get("options", [])}
        vals = [v for v in dict.fromkeys(args.getlist("c%d_v_%s" % (i, key))) if v in allowed]
        if not vals:
            continue
        op = "not" if args.get("c%d_op_%s" % (i, key)) == "not" else "is"
        spec["conditions"].append({"key": key, "op": op, "values": vals})
        q["$and"] = list(q.get("$and", [])) + [{"data." + key: {"$nin" if op == "not" else "$in": vals}}]
    cols = [c for c in dict.fromkeys(args.getlist("cols")) if c in dict(o["columns"])]
    spec["cols"] = cols
    return q, spec


def find_tickets(db, section_doc: Dict, q: Dict, cols: List[str]) -> Tuple[List[Dict], int]:
    ts = TicketSet(db, unfiltered(section_doc["config"]))
    total = db.records.count_documents(q)
    rows = []
    for r in db.records.find(q).sort("created_at", 1).limit(MAX_FIND):
        rows.append({"id": str(r["_id"]), "number": r.get("number", ""),
                     "cells": [_cell_for(ts, r, k) if k != "counted" else "" for k in cols]})
    return rows, total


def add_tickets(db, section_doc: Dict, table: str, ids: List[str], p: Dict) -> int:
    """Add the tickets picked on the query page to a ticket table (kept on refresh)."""
    from .util import oid

    t = _list_table(section_doc, table)
    ts = TicketSet(db, unfiltered(section_doc["config"]))
    have = {x["id"] for x in t["rows"]}
    keys = t["keys"]
    tags: Dict = {}
    if "counted" in keys:
        for k_ in [k for k in section_doc["config"].get("kpis") or [] if k in LIST_SETS]:
            q = ts.kpi_query(k_, p["start"], p["end"])
            for r in (db.records.find(q, {"_id": 1}) if q is not None else []):
                tags.setdefault(str(r["_id"]), []).append(SET_LABELS[k_])
    n = 0
    wanted = [oid(x) for x in ids[:MAX_FIND] if x]
    for r in db.records.find({"_id": {"$in": wanted}, "screen_id": {"$in": [s_["_id"] for s_ in ts.screens]},
                              "deleted": {"$ne": True}}).sort("created_at", 1):
        rid = "r:%s" % r["_id"]
        if rid in have:
            continue
        cells = [_cell(" · ".join(tags.get(str(r["_id"]), [])) if k == "counted" else _cell_for(ts, r, k))
                 for k in keys]
        row = {"id": rid, "record_id": str(r["_id"]), "screen_id": str(r["screen_id"]), "number": r.get("number", ""),
               "cells": cells, "note": "", "hidden": False, "manual": True}
        if table == "incidents":
            row["group"] = _group_label(ts, r)
        t["rows"].append(row)
        n += 1
    return n


def add_ticket(db, section_doc: Dict, number: str, p: Dict, table: str = "") -> dict:
    tables = (section_doc.get("content") or {}).get("tables", {})
    table = table or ("incidents" if "incidents" in tables else "tickets")
    t = tables.get(table)
    if not t or table_kind(table, t) != "list":
        raise BuilderError("This section has no ticket list.")
    ts = TicketSet(db, unfiltered(section_doc["config"]))
    r = db.records.find_one({"screen_id": {"$in": [s["_id"] for s in ts.screens]}, "deleted": {"$ne": True},
                             "number": (number or "").strip().upper()})
    if not r:
        raise BuilderError("No ticket %s in %s." % (number.strip(), ts.parent["name"] if ts.parent else "this ticket type"))
    rid = "r:%s" % r["_id"]
    if any(x["id"] == rid for x in t["rows"]):
        raise BuilderError("%s is already in the list." % r.get("number"))
    keys = t.get("keys") or ticket_columns(ts.screen)
    t["rows"].append({"id": rid, "record_id": str(r["_id"]), "screen_id": str(r["screen_id"]),
                      "number": r.get("number", ""), "cells": [_cell(_cell_for(ts, r, k)) for k in keys],
                      "note": "", "hidden": False, "manual": True})
    return r


def add_series(section_doc: Dict) -> None:
    ch = (section_doc.get("content") or {}).get("chart")
    if not ch:
        raise BuilderError("This section has no chart.")
    ch["series"].append({"id": "m:" + new_id(), "name": {"value": "New series", "data": ""},
                         "values": [{"value": "0", "data": ""} for _ in ch["periods"]], "hidden": False, "manual": True})


def remove_row(section_doc: Dict, table: str, row_id: str) -> None:
    t = (section_doc.get("content") or {}).get("tables", {}).get(table)
    if t:
        grid = t.get("kind") == "grid"
        t["rows"] = [r for r in t["rows"] if not (r["id"] == row_id and (grid or r.get("manual") or r.get("gone")))]
        sync_grid(section_doc)


def _int(form, name: str, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(form.get(name) or default)))
    except ValueError:
        raise BuilderError("Use whole numbers for counts and periods.")


def apply_settings(db, section_doc: Dict, form) -> None:
    cfg = section_doc["config"]
    type_ = section_doc["type"]
    if type_ == "grid":
        cols = [x.strip() for x in (form.get("grid_cols") or "").split(",") if x.strip()][:4]
        states = [x.strip() for x in (form.get("grid_states") or "").split(",") if x.strip()][:6]
        if not cols or not states:
            raise BuilderError("A status grid needs at least one column name and one status.")
        cfg["grid_cols"], cfg["grid_states"] = ", ".join(cols), ", ".join(states)
        cfg["grid_by"] = form.get("grid_by") if form.get("grid_by") in ("auto", "week", "day") else "auto"
    elif type_ == "tally":
        srcs = []
        for i in range(MAX_SOURCES):
            pid = form.get("src%d_parent" % i) or ""
            if not pid:
                continue
            ts = TicketSet(db, {"parent_id": pid})
            if not ts.ok:
                continue
            fk = form.get("src%d_field_%s" % (i, pid)) or ""
            srcs.append({"parent_id": pid, "field_key": fk if _field(ts.screen, fk) else ""})
        if not srcs:
            raise BuilderError("Pick at least one ticket type to count.")
        cfg["sources"] = srcs
        cfg["tally_basis"] = form.get("tally_basis") if form.get("tally_basis") in dict(TALLY_BASIS) else "new"
    elif type_ != "text":
        old_parent = cfg.get("parent_id")
        cfg["parent_id"] = form.get("parent_id", cfg.get("parent_id", ""))
        ts = TicketSet(db, unfiltered(cfg))
        if not ts.ok:
            raise BuilderError("Pick a ticket type that opens a screen.")
        opts = {f["key"]: f for f in option_fields(ts.screen)}
        changed = cfg["parent_id"] != old_parent
        for k in ("group_key", "category_key", "series_key", "count_key"):
            v = form.get(k, "" if changed else cfg.get(k, ""))
            cfg[k] = v if v in opts else ""
        filters = []
        for i in range(MAX_FILTERS):
            key = form.get("f%d_key" % i) or ""
            if key not in opts:
                continue
            allowed = {o["value"] for o in opts[key].get("options", [])}
            vals = [v for v in dict.fromkeys(form.getlist("f%d_v_%s" % (i, key))) if v in allowed]
            if vals:
                filters.append({"key": key, "op": "not" if form.get("f%d_op_%s" % (i, key)) == "not" else "is", "values": vals})
        cfg["filters"], cfg["filter_key"], cfg["filter_value"] = filters, "", ""
        choices = INC_KPIS if type_ == "incidents" else KPIS
        cfg["kpis"] = [k for k, _, _ in choices if form.get("kpi_" + k) == "1"]
        cfg["count_basis"] = form.get("count_basis") if form.get("count_basis") in dict(COUNT_BASIS) else "active"
        if type_ == "incidents":
            dkeys = {f["key"] for f in date_fields(ts.screen)}
            nkeys = {f["key"] for f in number_fields(ts.screen)}
            for k, allowed in (("start_key", dkeys), ("end_key", dkeys), ("duration_key", nkeys)):
                v = form.get(k, "" if changed else cfg.get(k, ""))
                cfg[k] = v if v in allowed else ""
            cfg["show_impact"] = form.get("show_impact") == "1"
        colkeys = {"title", "number", "created", "status", "owner", "closed"} | {f["key"] for f in column_fields(ts.screen)}
        if type_ == "incidents":
            colkeys.add("duration")
        picked = [c for c in dict.fromkeys(form.getlist("columns")) if c in colkeys]
        before = [c for c in (cfg.get("columns") or []) if c in picked]   # keep the order people had
        cols = before + [c for c in picked if c not in before]
        cfg["columns"] = cols or (incident_columns(ts.screen, cfg) if type_ == "incidents" else ticket_columns(ts.screen))
        for k in ("show_age", "show_top_new", "show_top_res", "show_list", "counted_col"):
            cfg[k] = form.get(k) == "1"
        cfg["top_n"] = _int(form, "top_n", 3, 1, 20)
        cfg["periods"] = _int(form, "periods", 3, 1, 12)
    cfg["show_notes"] = form.get("show_notes") == "1" or type_ == "text"


def move_section(report: dict, sid: str, step: int) -> None:
    secs = report["sections"]
    i = next((n for n, s in enumerate(secs) if s["id"] == sid), None)
    if i is None:
        return
    j = max(0, min(len(secs) - 1, i + step))
    secs.insert(j, secs.pop(i))


def edited_count(s: Dict) -> int:
    c = s.get("content") or {}
    n = sum(1 for k in c.get("kpis", []) for f in ("label", "sub", "value", "prev") if _edited(k.get(f)))
    for t in (c.get("tables") or {}).values():
        n += sum(1 for r in t["rows"] for x in r["cells"] if _edited(x)) + sum(1 for r in t["rows"] if r.get("manual"))
        n += sum(1 for h in t["head"] if _edited(h))
    ch = c.get("chart")
    if ch:
        n += sum(1 for sr in ch["series"] for v in sr["values"] if _edited(v))
    return n


def gaps(report: dict) -> List[str]:
    """Tips before generating (never blockers)."""
    out = []
    for s in report["sections"]:
        if s.get("hidden"):
            continue
        t = (s.get("content") or {}).get("tables", {}).get("tickets")
        if t and table_notes("tickets", t):
            missing = sum(1 for r in t["rows"] if not r.get("hidden") and not (r.get("note") or "").strip())
            if missing:
                out.append("%d ticket%s in “%s” %s no note." % (missing, "" if missing == 1 else "s",
                                                                s["title"]["value"], "has" if missing == 1 else "have"))
        if s["type"] == "chart" and s["config"].get("show_notes", True) and not (s.get("notes") or "").strip():
            out.append("“%s” has no highlights." % s["title"]["value"])
    return out


# ------------------------------------------------------------------ column mapping and recalculation
BUILTIN_COLUMNS = [("title", "Ticket no. · title"), ("number", "Ticket number"), ("created", "Date created"),
                   ("closed", "Date closed"), ("status", "Status"), ("owner", "Owner")]


def column_choices(db, section_doc: Dict) -> List[Tuple[str, str]]:
    """Everything a ticket table column can show, A to Z: every field of the section's screen
    (except files and tables) plus ticket number, created / closed dates, owner, status, and
    duration for incidents or "counted as" for ticket lists."""
    if section_doc["type"] in NO_TICKETS:
        return []
    ts = TicketSet(db, unfiltered(section_doc["config"]))
    out = [kv for kv in BUILTIN_COLUMNS if kv[0] != "title"]   # "Ticket no. · title" is not a field: not offered
    if section_doc["type"] == "incidents":
        out.append(("duration", "Duration (min)"))
    elif section_doc["config"].get("kpis"):
        out.append(("counted", "Counted as (KPI card)"))
    taken = {k for k, _ in out} | {"title"}
    labels = {l.lower() for _, l in out}
    for f in ScreenRepository.fields(ts.screen) if ts.screen else []:
        if f["control"] in ("file", "table"):
            continue
        if f["key"] in taken:
            if f["label"].lower() in labels:      # e.g. the Status field = the Status column
                continue
            out.append((FIELD + f["key"], f["label"]))
        else:
            out.append((f["key"], f["label"]))
    return sorted(out, key=lambda kv: kv[1].lower())


def _column_values(db, section_doc: Dict, t: Dict, key: str, p: Dict) -> List[str]:
    from .util import oid

    ts = TicketSet(db, unfiltered(section_doc["config"]))
    recs = {str(r["_id"]): r for r in db.records.find(
        {"_id": {"$in": [oid(x["record_id"]) for x in t["rows"] if x.get("record_id")]}})}
    tags: Dict = {}
    if key == "counted":
        for k_ in [k for k in section_doc["config"].get("kpis") or [] if k in LIST_SETS]:
            q = ts.kpi_query(k_, p["start"], p["end"])
            for r in (db.records.find(q, {"_id": 1}) if q is not None else []):
                tags.setdefault(str(r["_id"]), []).append(SET_LABELS[k_])
    out = []
    for row in t["rows"]:
        rec = recs.get(row.get("record_id") or "")
        if key == "counted":
            out.append(" · ".join(tags.get(row.get("record_id") or "", [])))
        else:
            out.append(_cell_for(ts, rec, key) if rec else "")
    return out


def _sync_columns(section_doc: Dict, keys: List[str]) -> None:
    cfg = section_doc["config"]
    if section_doc["type"] == "incidents":
        cfg["columns"] = list(keys)
    else:
        cfg["columns"] = [k for k in keys if k != "counted"]
        cfg["counted_col"] = "counted" in keys


def _list_table(section_doc: Dict, name: str) -> Dict:
    t = ((section_doc.get("content") or {}).get("tables") or {}).get(name)
    if not t or table_kind(name, t) != "list" or not t.get("keys"):
        raise BuilderError("That table has no columns to change.")
    return t


def add_column(db, section_doc: Dict, name: str, key: str, p: Dict) -> None:
    t = _list_table(section_doc, name)
    allowed = dict(column_choices(db, section_doc))
    if key not in allowed:
        raise BuilderError("Pick the field the new column shows.")
    if len(t["keys"]) >= 14:
        raise BuilderError("A table can have up to 14 columns.")
    for row, v in zip(t["rows"], _column_values(db, section_doc, t, key, p)):
        row["cells"].append(_cell(v))
    t["keys"].append(key)
    t["head"].append(_cell(allowed[key]))
    _sync_columns(section_doc, t["keys"])


def remove_column(section_doc: Dict, name: str, j: int) -> None:
    t = _list_table(section_doc, name)
    if len(t["keys"]) <= 1 or not 0 <= j < len(t["keys"]):
        raise BuilderError("A table needs at least one column.")
    for row in t["rows"]:
        if j < len(row["cells"]):
            row["cells"].pop(j)
    t["keys"].pop(j)
    t["head"].pop(j)
    _sync_columns(section_doc, t["keys"])


def remap_columns(db, section_doc: Dict, form, p: Dict) -> int:
    """Columns whose field was changed in the dropdown are refilled from that field (rows from
    tickets; rows added by hand get an empty cell). Returns how many columns changed."""
    tables = (section_doc.get("content") or {}).get("tables") or {}
    allowed = dict(column_choices(db, section_doc))
    changed = 0
    for name, t in tables.items():
        keys = t.get("keys")
        if not keys or table_kind(name, t) != "list":
            continue
        for j in range(len(keys)):
            k = form.get("t_%s_k%d" % (name, j))
            if not k or k == keys[j] or k not in allowed:
                continue
            for row, v in zip(t["rows"], _column_values(db, section_doc, t, k, p)):
                row["cells"][j] = _cell(v)
            keys[j] = k
            t["head"][j] = _cell(allowed[k])
            changed += 1
        if changed:
            _sync_columns(section_doc, keys)
    return changed


_DT_FORMATS = ("%d %b %Y, %I:%M %p", "%d %b %Y %I:%M %p", "%d %b %Y, %H:%M", "%d %b %Y %H:%M",
               "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%d/%m/%Y %H:%M", "%d %b %Y", "%Y-%m-%d")


def parse_when(text: str) -> Optional[datetime]:
    t = re.sub(r"\s+", " ", (text or "").strip())
    for fmt in _DT_FORMATS:
        try:
            return datetime.strptime(t, fmt)
        except ValueError:
            pass
    return None


def _signature(content: Dict) -> list:
    t = (content.get("tables") or {}).get("incidents")
    if not t:
        return []
    return [(r["id"], bool(r.get("hidden")), tuple(c["value"] for c in r["cells"])) for r in t["rows"]]


def recalc(section_doc: Dict, p: Dict, before: Optional[Dict]) -> bool:
    """Incidents: a changed start or end time sets the duration; changed durations (or rows
    hidden, added, removed) update downtime, availability, incident count and impact by entity.
    Returns True when anything was recalculated."""
    if section_doc.get("type") != "incidents":
        return False
    c = section_doc.get("content") or {}
    t = (c.get("tables") or {}).get("incidents")
    if not t:
        return False
    keys = t.get("keys") or []
    cfg = section_doc["config"]
    i_s = keys.index(cfg["start_key"]) if cfg.get("start_key") in keys else None
    i_e = keys.index(cfg["end_key"]) if cfg.get("end_key") in keys else None
    i_d = keys.index("duration") if "duration" in keys else None
    old_rows = {r[0]: r for r in _signature(before or {})}
    for r in t["rows"]:
        o = old_rows.get(r["id"])
        if i_d is None or i_s is None or i_e is None:
            break
        times_changed = o is None or o[2][i_s] != r["cells"][i_s]["value"] or o[2][i_e] != r["cells"][i_e]["value"]
        if not times_changed:
            continue
        a, b = parse_when(r["cells"][i_s]["value"]), parse_when(r["cells"][i_e]["value"])
        if a and b and b >= a:
            r["cells"][i_d]["value"] = str(int(round((b - a).total_seconds() / 60.0)))
    if before is not None and _signature(c) == _signature(before):
        return False
    if i_d is None:
        return False
    rows = [r for r in t["rows"] if not r.get("hidden")]
    down = sum((_num(r["cells"][i_d]["value"]) or 0) for r in rows)
    minutes = _minutes(p["start"], p["end"])
    old_down = sum((_num(x[2][i_d]) or 0) for x in _signature(before or {}) if not x[1]) if before else down
    for k in c.get("kpis") or []:
        if k["key"] == "downtime":
            k["value"]["value"] = "{:,}".format(down)
        elif k["key"] == "avail":
            k["value"]["value"] = _pct(100.0 - down * 100.0 / minutes)
        elif k["key"] == "count":
            k["value"]["value"] = str(len(rows))
        elif k["key"] == "avail_all":
            cur = _num(str(k["value"]["value"]).rstrip("%"))
            if cur is not None:
                all_down = (100.0 - cur) * minutes / 100.0 + (down - old_down)
                k["value"]["value"] = _pct(100.0 - all_down * 100.0 / minutes)
    imp = (c.get("tables") or {}).get("impact")
    if imp is not None:
        gk = cfg.get("group_key")
        i_g = keys.index(gk) if gk in keys else None
        per = Counter()
        for r in rows:
            g = (r["cells"][i_g]["value"] if i_g is not None else r.get("group")) or r.get("group") or "Not set"
            per[g] += _num(r["cells"][i_d]["value"]) or 0
        seen = set()
        for row in imp["rows"]:
            g = row["cells"][0]["value"]
            seen.add(g)
            m = per.get(g, 0)
            row["cells"][1]["value"] = "{:,}".format(m)
            row["cells"][2]["value"] = _pct(m * 100.0 / minutes)
        for g, m in sorted(per.items(), key=lambda kv: -kv[1]):
            if g not in seen and m:
                imp["rows"].append({"id": "m:" + new_id(), "cells": [_cell(g), {"value": "{:,}".format(m), "data": ""},
                                                                     {"value": _pct(m * 100.0 / minutes), "data": ""}],
                                    "hidden": False, "manual": True})
    return True


# ------------------------------------------------------------------ timeline (follow-up comments)
def timeline(db, record_id, start: Optional[datetime] = None, end: Optional[datetime] = None) -> List[Dict]:
    from .records import user_directory
    from .util import oid

    r = db.records.find_one({"_id": oid(record_id) if isinstance(record_id, str) else record_id},
                            {"comments": 1, "number": 1})
    if not r:
        return []
    names = user_directory()
    out = []
    for c in r.get("comments") or []:
        at = _aware(c.get("at"))
        if start and at and at < start or end and at and at >= end:
            continue
        text = (c.get("text") or "").strip()
        if not text and c.get("file"):
            text = "Attached %s" % c["file"].get("original_name", "a file")
        if not text:
            continue
        out.append({"at": timefmt.fmt(at, "%d %b %Y, %I:%M %p"), "day": timefmt.fmt(at, "%d %b %Y", with_label=False),
                    "by": (names.get(c.get("by")) or {}).get("name", c.get("by", "")), "text": text, "sort": at})
    out.sort(key=lambda x: x["sort"] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    for x in out:
        x.pop("sort")
    return out


# ------------------------------------------------------------------ chart drawing (SVG)
def chart_svg(ch: Dict, width: int = 640, height: int = 300) -> str:
    """Inline SVG of the chart as edited: grouped/stacked bars or lines, values on top."""
    if not ch:
        return ""
    series = [s for s in ch["series"] if not s.get("hidden")]
    periods = [p["value"] for p in ch["periods"]]
    if not series or not periods or ch.get("type") == "table":
        return ""
    vals = [[_num(v["value"]) or 0 for v in s["values"]] for s in series]
    kind = ch.get("type", "grouped")
    if kind == "stacked":
        top = max([sum(v[i] for v in vals) for i in range(len(periods))] + [1])
    else:
        top = max([x for v in vals for x in v] + [1])
    top *= 1.12
    ml, mr, mt, mb = 8, 8, 18, 26
    pw, ph = width - ml - mr, height - mt - mb
    y = lambda v: mt + ph * (1 - v / top)  # noqa: E731
    gw = pw / len(periods)
    e = html.escape
    out = ['<svg class="rb-chart" viewBox="0 0 %d %d" width="100%%" role="img" aria-label="%s" '
           'xmlns="http://www.w3.org/2000/svg" font-family="Inter, Arial, sans-serif">' % (width, height, e(ch["title"]["value"]))]
    out.append('<line x1="%d" x2="%d" y1="%.1f" y2="%.1f" stroke="#c9d2e3"/>' % (ml, width - mr, mt + ph, mt + ph))

    def label(v):
        n = _num(v)
        if n is None:
            return e(str(v))
        return ("{:,}k".format(int(round(n / 1000.0)))) if abs(n) >= 100000 else "{:,}".format(n)

    for i, pl in enumerate(periods):
        out.append('<text x="%.1f" y="%d" text-anchor="middle" font-size="11" fill="#5b6a7d">%s</text>'
                   % (ml + gw * i + gw / 2, height - 8, e(pl)))
    if kind == "line":
        for si, s in enumerate(series):
            col = SERIES[si % len(SERIES)]
            pts = ["%.1f,%.1f" % (ml + gw * i + gw / 2, y(vals[si][i])) for i in range(len(periods))]
            out.append('<polyline fill="none" stroke="%s" stroke-width="2" points="%s"/>' % (col, " ".join(pts)))
            for i in range(len(periods)):
                cx, cy = ml + gw * i + gw / 2, y(vals[si][i])
                out.append('<circle cx="%.1f" cy="%.1f" r="4" fill="%s" stroke="#fff" stroke-width="2"><title>%s · %s: %s</title></circle>'
                           % (cx, cy, col, e(s["name"]["value"]), e(periods[i]), label(vals[si][i])))
                if ch.get("show_values", True):
                    out.append('<text x="%.1f" y="%.1f" text-anchor="middle" font-size="10" fill="#0d253d">%s</text>'
                               % (cx, cy - 8, label(vals[si][i])))
    else:
        n = len(series)
        bw = min(34.0, (gw * 0.72) / (1 if kind == "stacked" else n) - 2)
        for i in range(len(periods)):
            if kind == "stacked":
                x = ml + gw * i + (gw - bw) / 2
                acc = 0
                for si in range(n):
                    v = vals[si][i]
                    if v <= 0:
                        continue
                    y0, y1 = y(acc), y(acc + v)
                    out.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="%s" stroke="#fff" stroke-width="1"><title>%s · %s: %s</title></rect>'
                               % (x, y1, bw, max(1, y0 - y1), SERIES[si % len(SERIES)], e(series[si]["name"]["value"]),
                                  e(periods[i]), label(v)))
                    acc += v
                if ch.get("show_values", True):
                    out.append('<text x="%.1f" y="%.1f" text-anchor="middle" font-size="10" fill="#0d253d">%s</text>'
                               % (x + bw / 2, y(acc) - 4, label(acc)))
            else:
                x0 = ml + gw * i + (gw - (bw + 2) * n) / 2
                for si in range(n):
                    v = vals[si][i]
                    x, top_y = x0 + si * (bw + 2), y(v)
                    h = max(1.0, mt + ph - top_y)
                    r = min(4.0, h, bw / 2)
                    out.append('<path d="M%.1f,%.1f V%.1f Q%.1f,%.1f %.1f,%.1f H%.1f Q%.1f,%.1f %.1f,%.1f V%.1f Z" fill="%s"><title>%s · %s: %s</title></path>'
                               % (x, mt + ph, top_y + r, x, top_y, x + r, top_y, x + bw - r, x + bw, top_y, x + bw, top_y + r,
                                  mt + ph, SERIES[si % len(SERIES)], e(series[si]["name"]["value"]), e(periods[i]), label(v)))
                    if ch.get("show_values", True):
                        out.append('<text x="%.1f" y="%.1f" text-anchor="middle" font-size="10" fill="#0d253d">%s</text>'
                                   % (x + bw / 2, top_y - 4, label(v)))
    out.append("</svg>")
    return "".join(out)


def legend(ch: Dict) -> List[Tuple[str, str]]:
    return [(s["name"]["value"], SERIES[i % len(SERIES)]) for i, s in
            enumerate([s for s in (ch or {}).get("series", []) if not s.get("hidden")])]


# ------------------------------------------------------------------ final report
def render_context(report: dict, app_name: str = "Pulse") -> Dict:
    p = stored_period(report)
    return {"report": report, "p": p, "app_name": app_name, "md": md_html, "svg": chart_svg, "legend": legend,
            "totals_row": totals_row, "table_kind": table_kind, "table_notes": table_notes,
            "state_colour": state_colour, "kind_label": dict(KINDS).get(report["kind"], ""),
            "visible": [s for s in report["sections"] if not s.get("hidden")]}


def render_html(report: dict, app_name: str = "Pulse", **extra) -> str:
    """The clean report page (needs a Flask app context)."""
    from flask import render_template

    return render_template("tools/rb_final.html", **render_context(report, app_name), **extra)


# ------------------------------------------------------------------ children: one per ticket type
def children(db) -> List[dict]:
    """The report's children: every active ticket type (parent menu with screens), menu order."""
    from .menus import MenuRepository

    return [p for p in MenuRepository(db).parents() if p.get("active", True) and screens_of(db, p["_id"])]


def child_info(report: dict, pid: str) -> Dict:
    p = stored_period(report)
    c = dict((report.get("children") or {}).get(str(pid)) or {})
    first = _local_day(c.get("from", "")) or p["first"]
    last = _local_day(c.get("to", "")) or p["last"]
    secs = child_sections(report, pid)
    state = "complete" if c.get("complete") else ("working" if secs else "todo")
    return dict(c, first=first, last=last, state=state, sections=secs,
                custom_range=(first, last) != (p["first"], p["last"]))


CHILD_STATES = {"todo": "Not started", "working": "In progress", "complete": "Complete"}


def child_sections(report: dict, pid: str) -> List[Dict]:
    return [x for x in report.get("sections", []) if x.get("child") == str(pid)]


def child_progress(db, report: dict) -> Dict:
    kids = children(db)
    states = [child_info(report, str(k["_id"]))["state"] for k in kids]
    c = Counter(states)
    return {"total": len(kids), "complete": c.get("complete", 0), "working": c.get("working", 0),
            "todo": c.get("todo", 0)}


def _set_child(db, report: dict, pid: str, **values) -> None:
    report.setdefault("children", {}).setdefault(str(pid), {}).update(values)
    db.rb_reports.update_one({"_id": report["_id"]},
                             {"$set": {**{"children.%s.%s" % (pid, k): v for k, v in values.items()},
                                       "updated_at": utcnow()}})


def mark_child(db, report: dict, pid: str, complete: bool, by: str) -> None:
    _set_child(db, report, pid, complete=complete, marked_by=by, marked_at=utcnow())
    pg = child_progress(db, report)
    report["state"] = "complete" if pg["total"] and pg["complete"] == pg["total"] else "draft"
    db.rb_reports.update_one({"_id": report["_id"]}, {"$set": {"state": report["state"]}})


def query_section(db, pid: str, title: str, query: Optional[Dict] = None, columns: Optional[List[str]] = None,
                  heads: Optional[List[str]] = None) -> Dict:
    cfg = {"parent_id": str(pid), "query": query or {"date_key": "created", "conditions": []},
           "columns": [], "kpis": [], "show_notes": False}
    sec = new_section(db, QUERY_TYPE, title.strip()[:160] or "Section", cfg)
    sec["child"] = str(pid)
    ts = TicketSet(db, cfg)
    allowed = dict(column_choices(db, sec)) if ts.ok else {}
    keys = list(columns or ["number", FIELD + "title", "status", "created"])
    keys = [k for k in keys if k in allowed] or [k for k in ("number", FIELD + "title") if k in allowed]
    head = [_cell(h) for h in (heads or [])][:len(keys)]
    head += [_cell(allowed.get(k, k)) for k in keys[len(head):]]
    cfg["columns"] = keys
    sec["content"] = {"kpis": [], "chart": None, "tables": {"tickets": {
        "title": _cell(""), "head": head, "rows": [], "totals": False, "keys": keys, "kind": "list", "notes": True}}}
    return sec


def add_section(db, report: dict, pid: str, title: str, by: str, **kw) -> Dict:
    sec = query_section(db, pid, title, **kw)
    sec["edited_by"], sec["edited_at"], sec["owner"], sec["state"] = by, utcnow(), by, "working"
    db.rb_reports.update_one({"_id": report["_id"]}, {"$push": {"sections": sec},
                                                      "$set": {"updated_by": by, "updated_at": utcnow()}})
    report["sections"].append(sec)
    _snapshot(db, report, sec, by, "Section added")
    return sec


def remove_section(db, report: dict, sid: str, by: str) -> None:
    db.rb_reports.update_one({"_id": report["_id"]}, {"$pull": {"sections": {"id": sid}},
                                                      "$set": {"updated_by": by, "updated_at": utcnow()}})
    report["sections"] = [x for x in report["sections"] if x["id"] != sid]


def section_query_args(sec: Dict) -> "MultiDictLike":
    q = (sec.get("config") or {}).get("query") or {}
    pairs = [("date_key", q.get("date_key", "created"))]
    for i, c in enumerate(q.get("conditions") or []):
        pairs.append(("c%d_key" % i, c["key"]))
        pairs.append(("c%d_op_%s" % (i, c["key"]), c.get("op", "is")))
        pairs += [("c%d_v_%s" % (i, c["key"]), v) for v in c.get("values") or []]
    return MultiDictLike(pairs)


class MultiDictLike:
    def __init__(self, pairs):
        self.pairs = list(pairs)

    def get(self, k, default=None):
        return next((v for kk, v in self.pairs if kk == k), default)

    def getlist(self, k):
        return [v for kk, v in self.pairs if kk == k]


def rerun_section(db, report: dict, sec: Dict) -> int:
    """Run a section's saved query for its child's time range: the table holds every ticket it
    finds (notes, hidden rows and edited cells of tickets still found are kept)."""
    p = stored_period(report)
    info = child_info(report, sec.get("child", ""))
    q, _ = find_query(db, sec, section_query_args(sec), p, (info["first"], info["last"]))
    t = sec["content"]["tables"]["tickets"]
    old = {r["id"]: r for r in t["rows"]}
    typed = [r for r in t["rows"] if not r.get("record_id")]     # rows added by hand stay
    t["rows"] = []
    ids = [str(r["_id"]) for r in db.records.find(q, {"_id": 1}).sort("created_at", 1).limit(MAX_FIND)]
    add_tickets(db, sec, "tickets", ids, p)
    for r in t["rows"]:
        o = old.get(r["id"])
        if o:
            r["note"], r["hidden"] = o.get("note", ""), o.get("hidden", False)
            for i, c in enumerate(r["cells"]):
                if i < len(o["cells"]) and _edited(o["cells"][i]):
                    c["value"] = o["cells"][i]["value"]
    n = len(t["rows"])
    t["rows"] += typed
    recount(t)
    return n


def refresh_query_rows(db, sec: Dict, p: Dict) -> None:
    """Refresh the cells of the tickets already in a query section (no tickets added or dropped)."""
    t = sec["content"]["tables"]["tickets"]
    for j, k in enumerate(t["keys"]):
        for row, v in zip(t["rows"], _column_values(db, sec, t, k, p)):
            if not row.get("record_id") or j >= len(row["cells"]):
                continue
            c = row["cells"][j]
            if _edited(c):
                c["data"] = v
            else:
                c["value"] = c["data"] = v


def set_child_range(db, report: dict, pid: str, first: date, last: date, by: str) -> int:
    if last < first:
        raise BuilderError("The time range ends before it starts.")
    if (last - first).days > MAX_CUSTOM_DAYS:
        raise BuilderError("The time range can be one year at most.")
    _set_child(db, report, pid, **{"from": first.isoformat(), "to": last.isoformat()})
    n = 0
    for sec in child_sections(report, pid):
        rerun_section(db, report, sec)
        store_section(db, report, sec, by, "Time range %s – %s" % (first.isoformat(), last.isoformat()), touch=False)
        n += 1
    return n


def _tpl_id(pid: str) -> str:
    return "rb_child_template:%s" % pid


def child_template(db, pid: str) -> Optional[dict]:
    return db.settings.find_one({"_id": _tpl_id(pid)})


def save_child_template(db, report: dict, pid: str, by: str) -> int:
    secs = []
    for x in child_sections(report, pid):
        t = (x.get("content") or {}).get("tables", {}).get("tickets") or {}
        secs.append({"title": x["title"]["value"], "query": (x.get("config") or {}).get("query") or {},
                     "columns": list(t.get("keys") or []), "heads": [h["value"] for h in t.get("head") or []]})
    if not secs:
        raise BuilderError("Add a section first: the template keeps this ticket type's sections and their queries.")
    db.settings.update_one({"_id": _tpl_id(pid)}, {"$set": {"sections": secs, "by": by, "at": utcnow()}}, upsert=True)
    return len(secs)


def apply_child_template(db, report: dict, pid: str, by: str) -> int:
    """Add the ticket type's template sections, their queries run for this report's time range."""
    tpl = child_template(db, pid)
    if not tpl or not tpl.get("sections"):
        raise BuilderError("There is no template for this ticket type yet.")
    n = 0
    for x in tpl["sections"]:
        sec = query_section(db, pid, x["title"], query=x.get("query"), columns=x.get("columns"), heads=x.get("heads"))
        sec["child"] = str(pid)
        report_secs = report.setdefault("sections", [])
        report_secs.append(sec)
        rerun_section(db, report, sec)
        report_secs.pop()
        add_section_doc(db, report, sec, by)
        n += 1
    return n


def add_section_doc(db, report: dict, sec: Dict, by: str) -> None:
    sec["edited_by"], sec["edited_at"], sec["state"] = by, utcnow(), "working"
    db.rb_reports.update_one({"_id": report["_id"]}, {"$push": {"sections": sec},
                                                      "$set": {"updated_by": by, "updated_at": utcnow()}})
    report["sections"].append(sec)
    _snapshot(db, report, sec, by, "Section from template")


def ordered(db, report: dict, child: Optional[str] = None) -> dict:
    """The report for View / PDF: sections grouped by ticket type in menu order (one child only
    with child=...), each with its ticket type's name."""
    names = {str(k["_id"]): k["name"] for k in children(db)}
    order = {pid: n for n, pid in enumerate(names)}
    secs = [dict(x, child_name=names.get(x.get("child", ""), "")) for x in report.get("sections", [])
            if not x.get("hidden") and (child is None or x.get("child") == child)]
    secs.sort(key=lambda x: order.get(x.get("child", ""), len(order)))
    return dict(report, sections=secs)


def ensure_indexes(db) -> None:
    # reports made before "one report per time range": give each its range key (first one wins)
    for r in db.rb_reports.find({"range_key": {"$exists": False}, "layout": {"$ne": True}}, {"period": 1}):
        try:
            key = range_key({"start": _aware(r["period"]["start"]), "end": _aware(r["period"]["end"])})
        except (KeyError, TypeError):
            continue
        if not db.rb_reports.find_one({"range_key": key}):
            db.rb_reports.update_one({"_id": r["_id"]}, {"$set": {"range_key": key}})
    db.rb_reports.create_index("updated_at")
    db.rb_versions.create_index([("report_id", 1), ("version", -1)])
    db.rb_versions.create_index([("report_id", 1), ("sid", 1), ("rev", -1)])
    db.rb_reports.create_index("range_key", unique=True, sparse=True)
    db.rb_reports.create_index([("period.start", -1)])


def delete(db, report: dict) -> None:
    db.rb_versions.delete_many({"report_id": report["_id"]})
    db.rb_finals.delete_many({"report_id": report["_id"]})
    db.rb_reports.delete_one({"_id": report["_id"]})
