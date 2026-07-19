"""School term-date reminders (US-E4-API-3, pending US-E8-API-1).

Registered now so the plugin framework's shape ("N rules registered, not
all necessarily live") is proven, but this rule has nothing to read yet:
``FamilyMember`` has no ``term_dates`` field until US-E8-API-1 (term-date
extraction and confirm flow) lands. Per US-E4-API-3's own guidance, a rule
blocked on an unbuilt dependency registers safely and simply never fires,
rather than blocking this whole story on E8.
"""
from __future__ import annotations

from app.automation.suggestion_rules.base import SuggestionRule


class TermDateRule(SuggestionRule):
    name = "term_date"

    def evaluate(self, user, brief_context: dict):
        # US-E8-API-1 hasn't landed: no `term_dates` field exists on
        # FamilyMember yet, so there is nothing for this rule to read. Always
        # inert until that story ships app/models/family_member.py's
        # term_dates field (see US-E8-02's suggestion-rule wiring).
        return None
