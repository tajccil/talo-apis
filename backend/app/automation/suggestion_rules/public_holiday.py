"""Public-holiday awareness (US-E4-API-3).

Registered now so the engine handles it like any other rule, but this rule
has no data source to read yet: this codebase has no public-holiday
connector, API key, or dataset anywhere (confirmed at implementation time —
grep for "holiday"/"public_holiday" across app/integrations turns up
nothing). Rather than reaching for a new, unscoped external API/credential,
this rule stays inert until a dedicated holiday-data source is planned and
approved. Always returns ``None``.
"""
from __future__ import annotations

from app.automation.suggestion_rules.base import SuggestionRule


class PublicHolidayRule(SuggestionRule):
    name = "public_holiday"

    def evaluate(self, user, brief_context: dict):
        return None
