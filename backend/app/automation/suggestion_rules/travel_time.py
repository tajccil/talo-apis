"""Long commute before the next event (US-E4-API-3).

Reuses whatever travel-duration data ``US-E3-API-2`` already computed for the
brief (``brief_context["travel"]`` — ``duration_seconds``, ``heavy_traffic``,
``summary``) rather than recomputing a route.
"""
from __future__ import annotations

from app.automation.suggestion_rules.base import SuggestionRule

_LONG_COMMUTE_SECONDS = 30 * 60


class TravelTimeRule(SuggestionRule):
    name = "travel_time"

    def evaluate(self, user, brief_context: dict):
        travel = brief_context.get("travel")
        if not isinstance(travel, dict):
            return None
        duration = travel.get("duration_seconds")
        long_commute = isinstance(duration, (int, float)) and duration >= _LONG_COMMUTE_SECONDS
        if not (long_commute or travel.get("heavy_traffic")):
            return None
        message = travel.get("summary") or "Your commute to the next event looks longer than usual today."
        return self.candidate(
            user, title="Long commute ahead", short_message=message, priority=5,
            metadata={"destination": travel.get("destination"), "duration_seconds": duration},
        )
