"""Rain before the commute (US-E4-API-3).

Reuses the brief's already-fetched ``weather`` dict and the existing wet-
weather check (``app.travel.travel_planner._weather_is_wet``) —
``app/brief/sections/summary_section.py::build_suggestions`` already applies
the identical check for its own one-liner, so this rule mirrors that
established signal rather than inventing a second "is it raining" heuristic.
"""
from __future__ import annotations

from app.automation.suggestion_rules.base import SuggestionRule
from app.travel import travel_planner


class WeatherContextRule(SuggestionRule):
    name = "weather_context"

    def evaluate(self, user, brief_context: dict):
        weather = brief_context.get("weather")
        if not isinstance(weather, dict) or not travel_planner._weather_is_wet(weather):
            return None
        return self.candidate(
            user, title="Rain expected today",
            short_message="Rain is expected before your commute — keep an umbrella handy.",
            priority=4, metadata={"condition": weather.get("condition")},
        )
