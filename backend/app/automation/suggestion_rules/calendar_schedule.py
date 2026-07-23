"""Back-to-back meetings (US-E4-API-3).

Fires when two of today's non-cancelled, non-all-day meetings are separated
by less than ``_GAP_THRESHOLD_MINUTES`` -- reads straight off
``brief_context["calendar"]`` (the brief's own enriched, chronologically
sorted event list; see ``app/brief/sections/calendar_section.py``), never
refetches the calendar itself.
"""
from __future__ import annotations

from datetime import datetime

from app.automation.suggestion_rules.base import SuggestionRule

_GAP_THRESHOLD_MINUTES = 15


def _parse(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


class CalendarScheduleRule(SuggestionRule):
    name = "calendar_schedule"

    def evaluate(self, user, brief_context: dict):
        events = [
            e for e in (brief_context.get("calendar") or [])
            if not e.get("cancelled") and not e.get("all_day")
        ]
        if len(events) < 2:
            return None
        # Already chronologically sorted by the brief; still sort defensively
        # since this rule doesn't own that guarantee.
        events = sorted(events, key=lambda e: e.get("start_time") or "")
        for a, b in zip(events, events[1:]):
            end = _parse(a.get("end_time"))
            start = _parse(b.get("start_time"))
            if end is None or start is None:
                continue
            gap_minutes = (start - end).total_seconds() / 60
            if 0 <= gap_minutes < _GAP_THRESHOLD_MINUTES:
                title_a = (a.get("title") or "an event").strip()
                title_b = (b.get("title") or "an event").strip()
                return self.candidate(
                    user,
                    title="Back-to-back meetings",
                    short_message=f"You have back-to-back meetings: \"{title_a}\" and \"{title_b}\".",
                    priority=6,
                    metadata={
                        "event_ids": [a.get("id"), b.get("id")],
                        "phrase": "What do I have on my calendar today?",
                    },
                )
        return None
