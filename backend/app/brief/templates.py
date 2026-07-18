"""Brief copy templates (US-E3-API-3).

Pure, I/O-free string builders so they unit-test in isolation. Kept as plain
functions/f-strings — no templating dependency — matching the codebase style
(e.g. ``intent_router.py``).
"""
from __future__ import annotations

from datetime import datetime

from app.travel import travel_planner  # _parse_dt: tolerant ISO / bare-date parser


def _period(now: datetime) -> str:
    """morning / afternoon / evening from the hour. Mirrors the boundaries the
    native ``formatGreeting()`` uses (noon, 17:00)."""
    hour = now.hour
    if hour < 12:
        return "morning"
    if hour < 17:
        return "afternoon"
    return "evening"


def build_greeting(display_name: str | None, event_count: int, now: datetime | None = None) -> str:
    """A personalised greeting: time-of-day + the user's name + today's real
    event count.

    - No name (not set during onboarding) -> a name-less greeting; never renders
      ``"Hi None"``/``"Hi undefined"`` or an empty name.
    - Zero events -> a "free day" phrasing, never ``"0 events"`` or an empty
      string.

    ``now`` should already be in the user's local timezone; defaults to UTC now.
    """
    now = now or datetime.utcnow()
    period = _period(now)
    name = (display_name or "").strip()
    name_part = f", {name}" if name else ""
    if event_count <= 0:
        return f"Good {period}{name_part}! You have a free day today."
    plural = "event" if event_count == 1 else "events"
    return f"Good {period}{name_part}! You have {event_count} {plural} today."


# Meeting-load thresholds used to phrase "busy" vs "free" in the brief greeting.
_BUSY_EVENTS = 4
# A meeting this soon warrants a "starts in N minutes" heads-up in the greeting.
_IMMINENT_MINUTES = 90


def _minutes_until_next(events: list[dict], now: datetime) -> tuple[str | None, int | None]:
    """(title, minutes-until-start) of the soonest still-upcoming TIMED event, or
    (None, None). Ignores all-day / cancelled / past events. ``now`` is aware."""
    best: tuple[str | None, int | None] = (None, None)
    for ev in events or []:
        if ev.get("cancelled") or ev.get("all_day"):
            continue
        start = travel_planner._parse_dt(ev.get("start_time"))
        if start is None or start < now:
            continue
        minutes = int((start - now).total_seconds() // 60)
        if best[1] is None or minutes < best[1]:
            best = (ev.get("title"), minutes)
    return best


def build_context_line(events: list[dict], now: datetime) -> str:
    """A single data-driven follow-on sentence for the greeting — meeting load,
    the next imminent meeting, or a free afternoon. Never invents data; returns
    an empty string when there's nothing meaningful to say.

    ``events`` are the brief's enriched calendar events; ``now`` is timezone-aware
    (the user's local now)."""
    active = [e for e in (events or []) if not e.get("cancelled")]
    if not active:
        return ""

    title, minutes = _minutes_until_next(active, now)
    if minutes is not None and minutes <= _IMMINENT_MINUTES:
        if minutes <= 0:
            return "Your next meeting is starting now."
        unit = "minute" if minutes == 1 else "minutes"
        what = title.strip() if (title or "").strip() else "Your next meeting"
        lead = "Your next meeting" if what == "Your next meeting" else f"“{what}”"
        return f"{lead} starts in {minutes} {unit}."

    if len(active) >= _BUSY_EVENTS:
        return "Today looks fairly busy — pace yourself and take short breaks."
    if now.hour < 12 and minutes is None:
        # Morning, and every remaining event is done/all-day → afternoon is clear.
        return "Your afternoon looks free — a good window for focused work."
    return ""


def build_brief_greeting(display_name: str | None, events: list[dict],
                         now: datetime | None = None) -> str:
    """The full-brief greeting: the base time-of-day + name + count line, plus a
    data-driven context sentence (busy day / next meeting / free afternoon)."""
    now = now or datetime.utcnow()
    active_count = len([e for e in (events or []) if not e.get("cancelled")])
    base = build_greeting(display_name, active_count, now=now)
    context = build_context_line(events, now)
    return f"{base} {context}".strip() if context else base
