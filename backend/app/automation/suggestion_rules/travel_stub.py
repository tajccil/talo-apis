"""Broader travel-derived suggestions (US-E4-API-5) — intentional stub.

Distinct from the live ``travel_time`` rule (US-E4-API-3, leave-by/commute
nudges from the brief's own travel-planning data): this stub reserves a slot
for a future, broader travel-suggestion source (e.g. trip planning) without
committing to any real logic now. Always returns ``None``.
"""
from __future__ import annotations

from app.automation.suggestion_rules.base import SuggestionRule


class TravelStubRule(SuggestionRule):
    name = "travel_stub"

    def evaluate(self, user, brief_context: dict):
        return None
