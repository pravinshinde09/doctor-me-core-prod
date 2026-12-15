"""Date/time helpers: canonical local dates (YYYY-MM-DD) per user timezone."""
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from doctor_me.core import catalog

_HINDI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def ascii_digits(s):
    return s.translate(_HINDI_DIGITS) if isinstance(s, str) else s


def tz(name):
    """ZoneInfo for an IANA name, falling back to the default timezone."""
    try:
        return ZoneInfo(name or catalog.DEFAULT_TIMEZONE)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo(catalog.DEFAULT_TIMEZONE)


def utcnow():
    return datetime.now(timezone.utc)


def as_utc(ts):
    """Firestore timestamps come back tz-aware; naive values are treated as UTC."""
    if ts is None:
        return None
    if isinstance(ts, str):
        try:
            ts = datetime.fromisoformat(ascii_digits(ts.strip()).replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(ts, datetime):
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def local_date(ts, tz_name):
    return as_utc(ts).astimezone(tz(tz_name)).date().isoformat()


def today_local(tz_name):
    return utcnow().astimezone(tz(tz_name)).date()


def normalize_date(value):
    """YYYY-MM-DD or legacy dd-MM-yyyy (ASCII or Devanagari) -> YYYY-MM-DD, else None."""
    if not isinstance(value, str):
        return None
    s = ascii_digits(value.strip())
    for fmt in ("%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            pass
    return None


def normalize_time(value):
    """'22:30', '10:30 PM', '१०:३० pm' -> 'HH:mm', else None."""
    if not isinstance(value, str):
        return None
    s = ascii_digits(value.strip()).lower().replace(".", "")
    m = re.fullmatch(r"(\d{1,2}):(\d{2})\s*(am|pm)?", s)
    if not m:
        return None
    hour, minute, period = int(m.group(1)), int(m.group(2)), m.group(3)
    if minute > 59:
        return None
    if period:
        if not 1 <= hour <= 12:
            return None
        if period == "pm" and hour != 12:
            hour += 12
        if period == "am" and hour == 12:
            hour = 0
    elif hour > 23:
        return None
    return f"{hour:02d}:{minute:02d}"


def to_number(value):
    """Numbers stored as strings (possibly Hindi digits) -> float, else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value.strip():
        try:
            return float(ascii_digits(value.strip()))
        except ValueError:
            return None
    return None


def period_range(period, tz_name):
    """Inclusive local date range [start, end] for a canonical period key."""
    today = today_local(tz_name)
    days = {"today": 1, "last_7_days": 7, "last_30_days": 30, "last_365_days": 365}
    if period == "yesterday":
        y = today - timedelta(days=1)
        return y, y
    n = days.get(period, 30)
    return today - timedelta(days=n - 1), today


def date_span(start: date, end: date):
    return [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]
