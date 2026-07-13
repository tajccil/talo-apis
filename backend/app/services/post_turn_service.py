"""The single deferred-work entry point for a completed chat turn:
(re)generate the conversation's summary (which also triggers re-embedding,
see ``conversation_summary_service``) and propose long-term-memory updates.

Both are genuinely side effects of a completed turn, not inputs to it — unlike
retrieval (which must happen synchronously, before the model call, since its
output feeds the prompt), summarization/embedding/extraction only pay off on a
*future* turn. So this is called from a background thread kicked off right
after the SSE stream finishes writing, never blocking time-to-first-token.

No task queue (Celery/RQ) exists in this codebase; ``run_post_turn_tasks`` is
the one place that would change (to ``.delay(...)``) if one is introduced
later — every call site stays a one-line change.
"""
from __future__ import annotations

import logging

from app.automation import memory_extractor
from app.services import conversation_summary_service, memory_service

log = logging.getLogger(__name__)


def run_post_turn_tasks(config, user, conversation_id: str, user_message: str = "",
                         assistant_reply: str = "") -> None:
    """Wraps each step in its own try/except so one failing never prevents
    the other from running. Safe to call from a background thread — takes
    ``config``/``user`` explicitly rather than touching Flask's request-bound
    globals, since none of those exist outside the request that spawned it."""
    try:
        if conversation_summary_service.needs_regeneration(
            conversation_id, every_n_messages=config.get("SUMMARY_REGEN_EVERY_N_MESSAGES", 8),
        ):
            conversation_summary_service.generate_summary(config, user, conversation_id)
    except Exception:  # noqa: BLE001 — a background side effect must never surface as an error
        log.exception("post_turn: summary regeneration failed for conversation %s", conversation_id)

    try:
        _extract_and_apply_memory(config, user, user_message, assistant_reply)
    except Exception:  # noqa: BLE001
        log.exception("post_turn: memory extraction failed for conversation %s", conversation_id)


def _extract_and_apply_memory(config, user, user_message: str, assistant_reply: str) -> None:
    if not memory_extractor.is_enabled(config) or not user_message.strip():
        return
    existing = [m.to_public_dict() for m in memory_service.memories_for_prompt(user)]
    candidates = memory_extractor.extract_candidates(config, user_message, assistant_reply, existing)
    if not candidates:
        return
    memory_service.apply_extraction(user, candidates, min_confidence=config.get("MEMORY_MIN_CONFIDENCE", 0.5))
