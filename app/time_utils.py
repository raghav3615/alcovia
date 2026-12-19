"""Date, time, and calendar policy utilities anchored to meta.json."""

from datetime import date, datetime, time, timedelta, timezone, tzinfo
import re
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.errors import ErrorCode, ToolError

IST = timezone(timedelta(hours=5, minutes=30), name="Asia/Kolkata")

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SLASH_DATE_RE = re.compile(r"^(\d{2})/(\d{2})/(\d{4})$")
_ISO_DATE_ONLY_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_DATETIME_LIKE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")


def parse_now_and_tz(meta: dict) -> tuple[datetime, tzinfo]:
    """Load the simulated clock and canonical timezone from meta.json."""
    tz_name = meta.get("timezone", "Asia/Kolkata")
    now_dt = datetime.fromisoformat(meta["now"])
    try:
        tz: tzinfo = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        if now_dt.tzinfo is not None:
            tz = now_dt.tzinfo
        elif tz_name in ("Asia/Kolkata", "Asia/Calcutta", "IST"):
            tz = IST
        else:
            raise
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=tz)
    return now_dt.astimezone(tz), tz


def parse_data_date(raw: str) -> date:
    """Parse dataset dates in either YYYY-MM-DD or DD/MM/YYYY format."""
    value = raw.strip()
    if _ISO_DATE_RE.match(value):
        return date.fromisoformat(value)
    match = _SLASH_DATE_RE.match(value)
    if match:
        day, month, year = int(match.group(1)), int(match.group(2)), int(match.group(3))
        return date(year, month, day)
    raise ValueError(f"Unrecognized date format: {raw!r}")


def parse_query_date(raw: Any, field_name: str) -> date:
    """Parse user-supplied YYYY-MM-DD date filters strictly."""
    if not isinstance(raw, str) or not raw.strip():
        raise ToolError(ErrorCode.INVALID_REQUEST, f"'{field_name}' must be a non-empty YYYY-MM-DD date string.")
    value = raw.strip()
    if not _ISO_DATE_RE.match(value):
        raise ToolError(
            ErrorCode.INVALID_REQUEST,
            f"'{field_name}' must use YYYY-MM-DD format (got {raw!r}).",
        )
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ToolError(ErrorCode.INVALID_REQUEST, f"Invalid calendar date for '{field_name}': {raw!r}.") from exc


def parse_iso_datetime(raw: str, tz: tzinfo) -> datetime:
    """Parse a dataset ISO-8601 datetime and convert it to the canonical timezone."""
    dt = datetime.fromisoformat(raw.strip())
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def parse_requested_datetime(raw: Any, tz: tzinfo) -> datetime:
    """Parse a caller-supplied datetime for rescheduling, requiring an explicit time."""
    if not isinstance(raw, str) or not raw.strip():
        raise ToolError(
            ErrorCode.INVALID_REQUEST,
            "'new_datetime' must be a non-empty ISO-8601 datetime string (e.g. '2026-12-28T17:30:00+05:30').",
        )
    value = raw.strip()
    if _ISO_DATE_ONLY_PREFIX_RE.match(value) or _SLASH_DATE_RE.match(value):
        raise ToolError(
            ErrorCode.NEEDS_CLARIFICATION,
            f"'{value}' specifies a date without a time. "
            f"Please provide both date and time in ISO-8601 format (e.g. '{value}T17:30:00+05:30').",
        )
    try:
        dt = datetime.fromisoformat(value)
    except ValueError as exc:
        if _ISO_DATETIME_LIKE_RE.match(value):
            raise ToolError(
                ErrorCode.INVALID_REQUEST,
                f"Invalid calendar date or time in 'new_datetime': {value!r}.",
            ) from exc
        raise ToolError(
            ErrorCode.NEEDS_CLARIFICATION,
            f"Could not parse '{value}' as an unambiguous ISO-8601 datetime. "
            "Please provide an exact date and time like '2026-12-28T17:30:00+05:30'.",
        ) from exc

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def format_ist(dt: datetime, tz: tzinfo) -> str:
    """Format a timezone-aware datetime consistently in the canonical timezone."""
    return dt.astimezone(tz).isoformat(timespec="seconds")


def is_in_winter_break(dt: datetime, tz: tzinfo, duration_min: int = 0) -> bool:
    """Check whether [dt, dt + duration) touches winter break (30 Dec to 3 Jan inclusive, per F016)."""
    start_local = dt.astimezone(tz)
    end_local = start_local + timedelta(minutes=max(duration_min - 1, 0))
    for local_d in {start_local.date(), end_local.date()}:
        if (local_d.month == 12 and local_d.day >= 30) or (local_d.month == 1 and local_d.day <= 3):
            return True
    return False


def overlaps_workshop(start_dt: datetime, duration_min: int, tz: tzinfo) -> bool:
    """Check whether [start, end) overlaps 2nd or 4th Saturday 11:00-13:00 IST workshops (per F009)."""
    local_start = start_dt.astimezone(tz)
    local_end = local_start + timedelta(minutes=duration_min)
    for check_day in {local_start.date(), local_end.date()}:
        if check_day.weekday() != 5:  # Saturday == 5
            continue
        nth_saturday = (check_day.day - 1) // 7 + 1
        if nth_saturday not in (2, 4):
            continue
        ws_start = datetime.combine(check_day, time(11, 0), tzinfo=tz)
        ws_end = datetime.combine(check_day, time(13, 0), tzinfo=tz)
        if local_start < ws_end and local_end > ws_start:
            return True
    return False
