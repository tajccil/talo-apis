"""Brief copy templates (US-E3-API-3).

Pure, I/O-free string builders so they unit-test in isolation. Kept as plain
functions/f-strings — no templating dependency — matching the codebase style
(e.g. ``intent_router.py``).
"""
from __future__ import annotations

from datetime import datetime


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
