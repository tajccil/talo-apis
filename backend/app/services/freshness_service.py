"""Freshness policy for knowledge answers: decide when the stored knowledge base
is fresh enough to answer from, versus when to note staleness and kick off a
background re-sync.

The routing layer only emits ``knowledge_query`` for recall questions with NO
explicit "latest" cue (see :func:`intent_router.knowledge_query_match`), so by
the time we get here we always answer from the KB — this module's job is to (a)
detect which implicated sources are stale so the answer can carry an "as of …"
note, and (b) trigger an async re-sync so the next question is fresher.
"""
from __future__ import annotations

import logging
import re

from app.models.sync_state import SyncState
from app.models.types import utcnow

log = logging.getLogger(__name__)

_LATEST_CUES = re.compile(
    r"\b(latest|newest|just now|right now|any new|anything new|refresh|"
    r"just came in|as of now|up to date|up-to-date)\b",
    re.I,
)


def wants_latest(message: str) -> bool:
    return bool(_LATEST_CUES.search(message or ""))


def stale_sources(config, user) -> list[str]:
    """Sources whose last successful sync is older than their staleness
    threshold (or which have never synced). Never raises."""
    thresholds = config.get("KNOWLEDGE_STALENESS_SECONDS") or {}
    default = config.get("KNOWLEDGE_STALENESS_DEFAULT_SECONDS", 3600)
    now = utcnow()
    stale: set[str] = set()
    try:
        for state in SyncState.objects(user_id=str(user.id)):
            limit = thresholds.get(state.service_key, default)
            last = state.last_synced_at
            if last is None or (now - last).total_seconds() > limit:
                stale.add(state.service_key)
    except Exception as exc:  # noqa: BLE001
        log.warning("freshness: stale_sources failed (%s)", exc)
    return sorted(stale)


def trigger_resync(user, sources: list[str]) -> None:
    """Best-effort background re-sync of the given (stale) sources. Never raises
    and never blocks the answer."""
    if not sources:
        return
    try:
        from app.integrations.sync import discovery
        from app.tasks import sync_queue

        eligible = {(s, r) for s, r in discovery.eligible_sources(user) if s in set(sources)}
        for service_key, resource in eligible:
            sync_queue.enqueue_source_sync(str(user.id), service_key, resource)
    except Exception as exc:  # noqa: BLE001
        log.warning("freshness: trigger_resync failed (%s)", exc)
