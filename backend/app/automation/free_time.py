"""Real free-time computation for a scheduling request with no time given.

Instead of asking a generic "what time?" question, read the day's calendar,
compute the actual open gaps, and offer those (US: "Free Time Assistant --
always calculate from the calendar, never suggest random hours").
"""
from __future__ import annotations

from datetime import datetime, timedelta

from app.automation import calendar_flow, conflict_check

# The window free gaps are computed within -- matches the spec's own worked
# example (busy 7-8am + 3-5pm -> free 8am-3pm + 5pm-11pm).
_WINDOW_START_HOUR = 7
_WINDOW_END_HOUR = 23


def compute_free_windows(user, provider: str, date_str: str, tzinfo) -> list[tuple[datetime, datetime]] | None:
    """Free gaps on ``date_str`` (``YYYY-MM-DD``) for ``provider``
    ("google"/"microsoft"), within the working-day window. ``None`` on any
    failure (bad date, not connected, API error) -- the caller falls back to
    the plain "what time?" question."""
    try:
        y, m, d = (int(x) for x in date_str.split("-"))
        day_start = datetime(y, m, d, tzinfo=tzinfo)
    except (ValueError, TypeError):
        return None
    day_end = day_start + timedelta(days=1)

    try:
        events = calendar_flow.list_events_between(user, provider, day_start, day_end)
    except Exception:  # noqa: BLE001 -- best-effort; never blocks scheduling
        return None

    busy = []
    for e in events or []:
        if conflict_check.is_all_day(e.get("start")):
            continue
        start = conflict_check.parse_event_dt(e.get("start"), tzinfo)
        end = conflict_check.parse_event_dt(e.get("end"), tzinfo)
        if start and end:
            busy.append((start, end))

    window_start = day_start.replace(hour=_WINDOW_START_HOUR)
    window_end = day_start.replace(hour=_WINDOW_END_HOUR)
    return conflict_check.free_gaps(busy, window_start, window_end)


def phrase_availability(gaps: list[tuple[datetime, datetime]]) -> str:
    """A standalone answer to "when am I free?" — the open gaps as a plain
    statement (no "which time works?" scheduling tail). Unlike
    ``phrase_free_windows`` this never returns None: an empty list means the
    working day is fully booked, which is itself the answer."""
    if not gaps:
        return "You're fully booked during your working hours then — no open slots."
    ranges = ", ".join(
        f"{conflict_check.fmt_time(s)}–{conflict_check.fmt_time(e)}" for s, e in gaps
    )
    return f"You're free during {ranges}."


def phrase_free_windows(gaps: list[tuple[datetime, datetime]]) -> str | None:
    """"You're available during 8:00 AM-3:00 PM and 5:00 PM-11:00 PM. Which
    time works for you?" -- None for an empty/packed day, so the caller falls
    back to the plain question rather than saying "you're available during"
    followed by nothing."""
    if not gaps:
        return None
    ranges = ", ".join(f"{conflict_check.fmt_time(s)}–{conflict_check.fmt_time(e)}" for s, e in gaps)
    return f"You're available during {ranges}. Which time works for you?"
