"""Time-sensitive unread email (US-E4-API-3).

Reads ``brief_context["importantEmails"]`` — the brief's own read-only,
already-synced email digest (``app/brief/sections/email_section.py``),
grouped by priority — rather than issuing a fresh Gmail query. Fires on the
groups that most plausibly mean "someone is waiting on you"
(``high_priority``, ``action_required``), not the whole inbox.
"""
from __future__ import annotations

from app.automation.suggestion_rules.base import SuggestionRule

_URGENT_GROUPS = ("high_priority", "action_required")


class GmailTimeSensitiveRule(SuggestionRule):
    name = "gmail_time_sensitive"

    def evaluate(self, user, brief_context: dict):
        groups = brief_context.get("importantEmails") or []
        urgent = [g for g in groups if g.get("group") in _URGENT_GROUPS and g.get("count")]
        if not urgent:
            return None
        total = sum(g.get("count") or 0 for g in urgent)
        plural = "" if total == 1 else "s"
        return self.candidate(
            user, title="Important email waiting",
            short_message=f"You have {total} time-sensitive email{plural} to review.",
            priority=5,
            metadata={
                "groups": [g.get("group") for g in urgent],
                "phrase": "Show unread emails",
            },
        )
