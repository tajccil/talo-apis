"""Daily Brief service (US-E3-API-1) — events-only MVP.

The Daily Brief is the home-screen payoff for connecting a calendar. This first
slice returns **today's events only**; ``weather``/``travel``/``greeting`` are
present as ``null`` placeholders so the native home screen can build against the
final envelope now, and US-E3-API-2/-3 fill them in as purely additive fields.

Kept free of Flask/HTTP concerns (timezone is passed in, not read from
``current_app``) so it is unit-testable without a request context. It is a thin
wrapper over the calendar aggregator (US-E1-API-5) and reuses that event shape
verbatim — there is deliberately no second event schema.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore

from app.calendar import calendar_aggregator


def _tz(tz_name: str | None):
    if tz_name and ZoneInfo is not None:
        try:
            return ZoneInfo(tz_name)
        except Exception:
            pass
    return timezone.utc


def parse_brief_date(raw: str | None, tz) -> date:
    """Target date for the brief: a ``YYYY-MM-DD`` query param, else *today* in
    the user's timezone. Raises ``ValueError`` on a malformed param so the API
    can answer 400 rather than silently defaulting."""
    if raw is None or raw == "":
        return datetime.now(tz).date()
    return date.fromisoformat(raw)  # ValueError on anything but YYYY-MM-DD


def _local_date(start_time, tz) -> date | None:
    """The calendar-day an event falls on, in the target timezone.

    Handles both timed events (``2026-07-11T09:00:00Z`` / with an offset) and
    all-day events (a bare ``2026-07-11`` date, which is not timezone-shifted).
    Unparseable values return ``None`` so the event is excluded rather than
    crashing the brief.
    """
    if not isinstance(start_time, str) or not start_time.strip():
        return None
    value = start_time.strip()
    try:
        if "T" in value or " " in value:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(tz).date()
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def get_daily_brief(user, date=None, tz_name: str | None = None) -> dict:
    """Return the Daily Brief envelope for ``user`` on ``date`` (default: today).

    ``date`` is an optional ``YYYY-MM-DD`` string. ``tz_name`` is the user's
    timezone (an IANA name); until profiles land (US-E2-API-2) the caller passes
    the server ``DEFAULT_TIMEZONE``, falling back to UTC.
    """
    tz = _tz(tz_name)
    target = parse_brief_date(date, tz)

    # Scope the aggregator fetch to the target day, then filter defensively by
    # local date -- the aggregator's window is provider-dependent, but the brief
    # contract is strictly "this one day".
    start_iso = datetime.combine(target, datetime.min.time(), tz).isoformat()
    end_iso = datetime.combine(target + timedelta(days=1), datetime.min.time(), tz).isoformat()

    events = calendar_aggregator.get_unified_events(user, start_iso, end_iso)
    todays = [e for e in events if _local_date(e.get("start_time"), tz) == target]
    # The aggregator already sorts, but sort here too so the brief's own contract
    # ("events sorted by start_time") holds regardless of the source.
    todays.sort(key=lambda e: e.get("start_time") or "")

    return {
        "date": target.isoformat(),
        "events": todays,
        # Additive placeholders — locked now so native builds against the final
        # shape. US-E3-API-2 fills weather/travel; US-E3-API-3 fills greeting;
        # US-E4-API-2 fills suggestions.
        "weather": None,
        "travel": None,
        "greeting": None,
        "suggestions": [],
    }
