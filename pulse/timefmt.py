"""System timestamps are stored in UTC and always shown in one portal time zone.

The default is Gulf Standard Time (Asia/Dubai, UTC+4, no daylight saving). Change it with
app.timezone and app.timezone_label in config.yaml.
"""
from datetime import datetime, timedelta, timezone
from typing import Optional

_TZ = timezone(timedelta(hours=4), "GST")
_LABEL = "GST"


def configure(name: str = "Asia/Dubai", label: str = "GST") -> None:
    global _TZ, _LABEL
    try:
        from zoneinfo import ZoneInfo  # Python 3.9+

        _TZ = ZoneInfo(name)
    except Exception:  # tz database missing: Dubai has a fixed +4 offset
        _TZ = timezone(timedelta(hours=4), label)
    _LABEL = label


def tz():
    return _TZ


def label() -> str:
    return _LABEL


def to_local(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:  # stored values are UTC
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(_TZ)


def fmt(dt: Optional[datetime], pattern: str = "%d %b %Y %H:%M", with_label: bool = True) -> str:
    local = to_local(dt)
    if local is None:
        return ""
    return local.strftime(pattern) + ((" " + _LABEL) if with_label else "")


def local_day_start_utc(day: datetime) -> datetime:
    """Midnight of a portal-time-zone calendar day, as an aware UTC datetime."""
    return day.replace(tzinfo=_TZ).astimezone(timezone.utc) if day.tzinfo is None \
        else day.astimezone(timezone.utc)


def now_local() -> datetime:
    return datetime.now(timezone.utc).astimezone(_TZ)
