"""Notes/Keep-derived suggestions (US-E4-API-5) — intentional stub.

Proves the plugin interface generalises to a future suggestion source
without committing to any real logic now. Always returns ``None``.
"""
from __future__ import annotations

from app.automation.suggestion_rules.base import SuggestionRule


class KeepStubRule(SuggestionRule):
    name = "keep_stub"

    def evaluate(self, user, brief_context: dict):
        return None
