"""The rule-plugin interface every suggestion source implements (US-E4-API-2).

A rule is a small, stateless object: given the signed-in user and the
``brief_context`` dict ``app/brief/full_brief.py::get_full_brief`` already
assembled (``events``, ``weather``, ``travel``, ``tasks``, ...), it either
fires (an unsaved ``Suggestion``) or doesn't (``None``). Rules never fetch
data the brief hasn't already put on ``brief_context`` unless explicitly
documented (e.g. ``gift_reminder`` reads ``FamilyMember`` directly, since
birthdays aren't part of the brief) -- and never write/execute anything;
only the engine persists the winner.

``name`` must match the value the rule sets as the returned suggestion's
``source`` -- this is what the lifecycle API and any future analytics
attribute a suggestion back to.
"""
from __future__ import annotations

from app.models.suggestion import Suggestion


class SuggestionRule:
    name: str = ""

    def evaluate(self, user, brief_context: dict) -> Suggestion | None:
        """Return a candidate (unsaved) ``Suggestion`` naming this rule as its
        ``source``, or ``None`` if the rule's trigger condition isn't met."""
        raise NotImplementedError

    def candidate(self, user, *, title: str, short_message: str | None = None,
                  priority: int = 0, metadata: dict | None = None) -> Suggestion:
        """Build the unsaved ``Suggestion`` a firing rule returns -- every
        concrete rule uses this instead of constructing ``Suggestion`` by
        hand, so ``user_id``/``source`` are never forgotten or mistyped."""
        return Suggestion(
            user_id=str(user.id), source=self.name, title=title,
            short_message=short_message, priority=priority, metadata=metadata or {},
        )
