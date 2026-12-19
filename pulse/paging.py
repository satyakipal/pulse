"""Shared paging and date-range helpers for tables and exports."""
from datetime import datetime, timedelta
from typing import List, Optional, Sequence, Tuple

from flask import request

from . import timefmt
from .util import utcnow

PAGE_SIZES = (10, 25, 50, 100)
SEARCH_CAP = 500          # a search shows at most this many results, then asks for filters
TEXT_WINDOW_DAYS = 183    # text searches look at the last 6 months unless a time frame is picked
MAX_SPAN_DAYS = 366       # longest custom range for dashboards, ledger searches and exports
DEFAULT_PAGE_SIZE = 25

# Export time frames: key -> (label, days back). "year" uses a picked year, "custom" from/to
# dates. Every export covers at most 1 year; longer than BACKGROUND_DAYS runs in the background.
RANGES = {
    "today": ("Today", -1),
    "7d": ("Last 7 days", 7),
    "1m": ("Last 1 month", 31),
    "3m": ("Last 3 months", 92),
    "1y": ("Last 12 months", 365),
    "year": ("A calendar year", 0),
    "custom": ("Custom dates (max 1 year)", 0),
}
BACKGROUND_DAYS = 100


def page_args(default: int = DEFAULT_PAGE_SIZE) -> Tuple[int, int]:
    page = max(request.args.get("page", 1, type=int) or 1, 1)
    per_page = request.args.get("per_page", default, type=int)
    if per_page not in PAGE_SIZES:
        per_page = default
    return page, per_page


def paginate(items: Sequence, page: int, per_page: int) -> List:
    start = (max(page, 1) - 1) * per_page
    return list(items[start:start + per_page])


def parse_range(args) -> Tuple[Optional[datetime], Optional[datetime], str]:
    """(since, until, label) in UTC for the export time frame in the request; until None = now.

    Custom dates are calendar days in the portal time zone (GST); "to" is inclusive.
    Raises ValueError when dates are missing or malformed, or span more than a year.
    """
    key = args.get("range", "1m")
    if key not in RANGES:
        raise ValueError("Pick a time frame of at most 1 year.")
    if key == "today":
        today = timefmt.now_local().replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)
        return timefmt.local_day_start_utc(today), None, "Today"
    if key == "year":
        raw = str(args.get("year", ""))
        if not raw.isdigit() or not 2000 <= int(raw) <= timefmt.now_local().year:
            raise ValueError("Pick a year.")
        since, until = year_bounds(int(raw))
        return since, until, "Year %s" % raw
    if key == "custom":
        raw_from, raw_to = args.get("from", ""), args.get("to", "")
        if not raw_from:
            raise ValueError("Pick a start date (and an end date, or it runs to today).")
        try:
            d_from = datetime.strptime(raw_from, "%Y-%m-%d")
            d_to = datetime.strptime(raw_to, "%Y-%m-%d") if raw_to else None
        except ValueError:
            raise ValueError("Dates must look like 2026-12-31.")
        if d_to and d_to < d_from:
            raise ValueError("The end date is before the start date.")
        last = d_to or timefmt.now_local().replace(tzinfo=None)
        if (last - d_from).days + 1 > MAX_SPAN_DAYS:
            raise ValueError("An export can cover at most 1 year. Pick a shorter range, or export one year at a time.")
        since = timefmt.local_day_start_utc(d_from)
        until = timefmt.local_day_start_utc(d_to + timedelta(days=1)) if d_to else None
        label = "%s to %s" % (raw_from, raw_to or "today")
        return since, until, label
    return utcnow() - timedelta(days=RANGES[key][1]), None, RANGES[key][0]


def span_days(since: datetime, until: Optional[datetime]) -> int:
    return ((until or utcnow()) - since).days


def run_page(col, query: dict, sort, page: int = 1, page_size: Optional[int] = None,
             cap: Optional[int] = None, projection: Optional[dict] = None, stream: bool = False):
    """(rows, total) for one page. With cap, counting stops at cap + 1 (total > cap means
    "too many") and no page past the cap is served. stream=True returns (cursor, total) for
    every match, read in batches (exports)."""
    total = col.count_documents(query, limit=cap + 1) if cap else col.count_documents(query)
    cursor = col.find(query, projection).sort(*sort)
    if stream:
        return cursor.batch_size(500), total
    if page_size:
        skip = (max(page, 1) - 1) * page_size
        limit = page_size
        if cap:
            if skip >= cap:
                return [], total
            limit = min(page_size, cap - skip)
        cursor = cursor.skip(skip).limit(limit)
    elif cap:
        cursor = cursor.limit(cap)
    return list(cursor), total


def year_bounds(year: int):
    """UTC instants of 1 Jan <year> and 1 Jan <year+1> in the portal time zone."""
    return (timefmt.local_day_start_utc(datetime(year, 1, 1)),
            timefmt.local_day_start_utc(datetime(year + 1, 1, 1)))
