"""An upcoming online meeting starting soon (US-E4-API-3).

Distinct from ``calendar_schedule`` (which flags a tight GAP between two
meetings): this flags a single imminent meeting that has a video link,
worth a "join soon" nudge. Reads ``brief_context["calendar"]``'s
``meeting_link`` field (already extracted by the brief's calendar section)
rather than querying the Meet connector again.
"""
from __future__ import annotations

from datetime import datetime, timezone

from app.automation.suggestion_rules.base import SuggestionRule

_WINDOW_MINUTES = 15


def _parse(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


class MeetUpcomingRule(SuggestionRule):
    name = "meet_upcoming"

    def evaluate(self, user, brief_context: dict):
        now = datetime.now(timezone.utc)
        for event in brief_context.get("calendar") or []:
            if event.get("cancelled") or event.get("all_day") or not event.get("meeting_link"):
                continue
            start = _parse(event.get("start_time"))
            if start is None:
                continue
            minutes_away = (start - now).total_seconds() / 60
            if 0 <= minutes_away <= _WINDOW_MINUTES:
                title = (event.get("title") or "your meeting").strip()
                return self.candidate(
                    user, title="Meeting starting soon",
                    short_message=f"\"{title}\" starts in {int(minutes_away)} minutes — join when ready.",
                    priority=8,
                    metadata={
                        "event_id": event.get("id"),
                        "meeting_link": event.get("meeting_link"),
                    },
                )
        return None
