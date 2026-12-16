"""Shared paging and date-range helpers for tables and exports."""
from datetime import datetime, timedelta
from typing import List, Optional, Sequence, Tuple

from flask import request

from . import timefmt
from .util import utcnow

PAGE_SIZES = (10, 25, 50, 100)
DEFAULT_PAGE_SIZE = 25

# Export time frames: key -> (label, days back; 0 = no limit). "custom" uses from/to dates.
RANGES = {
    "all": ("All time", 0),
    "today": ("Today", -1),
    "7d": ("Last 7 days", 7),
    "1m": ("Last 1 month", 31),
    "3m": ("Last 3 months", 92),
    "1y": ("Last 12 months", 366),
    "custom": ("Custom dates", 0),
}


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
    """(since, until, label) in UTC for the export time frame in the request.

    Custom dates are calendar days in the portal time zone (GST); "to" is inclusive.
    Raises ValueError when custom dates are missing or malformed.
    """
    key = args.get("range", "all")
    if key not in RANGES:
        key = "all"
    if key == "all":
        return None, None, RANGES[key][0]
    if key == "today":
        today = timefmt.now_local().replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)
        return timefmt.local_day_start_utc(today), None, "Today"
    if key == "custom":
        raw_from, raw_to = args.get("from", ""), args.get("to", "")
        if not raw_from and not raw_to:
            raise ValueError("Pick a start date, an end date, or both.")
        try:
            d_from = datetime.strptime(raw_from, "%Y-%m-%d") if raw_from else None
            d_to = datetime.strptime(raw_to, "%Y-%m-%d") if raw_to else None
        except ValueError:
            raise ValueError("Dates must look like 2026-12-31.")
        if d_from and d_to and d_to < d_from:
            raise ValueError("The end date is before the start date.")
        since = timefmt.local_day_start_utc(d_from) if d_from else None
        until = timefmt.local_day_start_utc(d_to + timedelta(days=1)) if d_to else None
        label = "%s to %s" % (raw_from or "start", raw_to or "today")
        return since, until, label
    return utcnow() - timedelta(days=RANGES[key][1]), None, RANGES[key][0]
