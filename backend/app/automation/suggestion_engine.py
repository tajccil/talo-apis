"""Orchestrates the rule plugins into at most one suggestion per Daily Brief
load (US-E4-API-2).

Iterates ``suggestion_rules.REGISTERED_RULES``, collects every firing
candidate, ranks them, and saves the winner. One rule raising never stops
the others -- the same guard-and-log shape ``app/brief/full_brief.py``
already uses for its own sections, reused here rather than reinvented.

Selection is AI-driven (US-E4-API-4, ``suggestion_ai.rank_and_personalize``)
with a deterministic placeholder fallback (highest declared ``priority``) for
when Gemini is unavailable, times out, or returns something unusable -- so a
suggestion is never lost to an AI outage.

On refresh, at most one ACTIVE suggestion is kept: same-source winners are
updated in place; other ACTIVE rows are expired (no duplicate topSuggestions).
"""
from __future__ import annotations

import logging
import time

from app.automation import suggestion_ai
from app.automation.suggestion_rules import REGISTERED_RULES
from app.models.suggestion import (
    ACTIVE_STATUSES,
    STATUS_EXPIRED,
    STATUS_GENERATED,
    InvalidTransition,
    Suggestion,
)
from app.models.types import utcnow

log = logging.getLogger(__name__)


def _guarded_evaluate(rule, user, brief_context: dict) -> Suggestion | None:
    """One rule's exception must never stop the others."""
    name = getattr(rule, "name", None) or rule.__class__.__name__
    started = time.monotonic()
    try:
        result = rule.evaluate(user, brief_context)
        log.info("suggestion_rule.ok rule=%s fired=%s ms=%d",
                  name, result is not None, int((time.monotonic() - started) * 1000))
        return result
    except Exception:  # noqa: BLE001 — a rule must never fail the engine
        log.warning("suggestion_rule.error rule=%s ms=%d",
                    name, int((time.monotonic() - started) * 1000), exc_info=True)
        return None


def placeholder_rank(candidates: list[Suggestion]) -> Suggestion:
    """Deterministic fallback ranking: highest declared ``priority``; ties
    keep the first-registered candidate (stable ``max`` over insertion
    order). Used directly when AI ranking is disabled/unavailable, and as
    ``suggestion_ai.rank_and_personalize``'s own fallback on any failure."""
    return max(candidates, key=lambda c: c.priority)


def _expire_active(user_id: str, *, keep_id=None) -> None:
    """Expire every ACTIVE suggestion for ``user_id`` except ``keep_id``."""
    for old in Suggestion.objects(user_id=user_id, status__in=list(ACTIVE_STATUSES)):
        if keep_id is not None and old.id == keep_id:
            continue
        try:
            old.transition(STATUS_EXPIRED)
        except InvalidTransition:
            old.status = STATUS_EXPIRED
            old.updated_at = utcnow()
        old.save()


def run_suggestion_engine(user, config: dict, brief_context: dict) -> Suggestion | None:
    """Run every registered rule, AI-rank (or placeholder-rank) the firing
    candidates, and save (at most) one winner.

    Returns ``None`` when no rule fires (per US-E4-API-2 AC: "given no rules
    fire then no suggestion")."""
    candidates = [
        c for c in (_guarded_evaluate(rule, user, brief_context) for rule in REGISTERED_RULES)
        if c is not None
    ]
    if not candidates:
        return None

    winner = suggestion_ai.rank_and_personalize(config, user, candidates)
    if winner is None:
        winner = placeholder_rank(candidates)

    uid = str(user.id)
    existing = (
        Suggestion.objects(user_id=uid, source=winner.source, status__in=list(ACTIVE_STATUSES))
        .order_by("-updated_at")
        .first()
    )
    if existing is not None:
        _expire_active(uid, keep_id=existing.id)
        existing.title = winner.title
        existing.short_message = winner.short_message
        existing.reason = winner.reason
        existing.priority = winner.priority
        existing.metadata = winner.metadata or {}
        existing.status = STATUS_GENERATED
        existing.snoozed_until = None
        existing.updated_at = utcnow()
        existing.save()
        return existing

    _expire_active(uid)
    winner.status = STATUS_GENERATED
    winner.save()
    return winner
