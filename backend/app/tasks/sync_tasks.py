"""Celery tasks for background knowledge sync.

- ``run_source_sync`` — advance one (user, service, resource) delta pass
  (Phase 1) then enrich the pending items (Phase 2). Runs on the ``sync`` queue
  so it never competes with interactive chat LLM jobs on the ``llm`` queue.
- ``enrich_batch`` — Phase-2 enrichment over pending ``KnowledgeItem``s.
- ``enqueue_due_syncs`` — the Celery Beat dispatcher: enumerates active
  connected accounts (Microsoft and Google) × their eligible sources and
  enqueues those due to run, bootstrapping ``SyncState`` for newly-connected
  accounts. Gated by ``KNOWLEDGE_SYNC_ENABLED`` so it is a no-op until the
  feature is turned on.

Mirrors ``llm_tasks``: task bodies delegate to plain ``_core`` functions so the
inline (broker-down / eager) path in ``sync_queue`` runs the exact same code.
"""
from __future__ import annotations

import logging
from datetime import timedelta, timezone

from flask import current_app
from mongoengine import Q

from app.integrations.sync import delta_driver, discovery
from app.models.connected_account import CONNECTION_ACTIVE, ConnectedAccount
from app.models.knowledge_item import KnowledgeItem
from app.models.sync_state import STATUS_THROTTLED
from app.models.types import utcnow
from app.models.user import User
from app.services import knowledge_ingest_service as ingest
from app.tasks.celery_app import celery

log = logging.getLogger(__name__)


@celery.task(name="app.tasks.run_source_sync")
def run_source_sync(user_id: str, service_key: str, resource: str) -> dict | None:
    return _run_source_sync_core(user_id, service_key, resource)


def run_source_sync_inline(user_id: str, service_key: str, resource: str) -> dict | None:
    return _run_source_sync_core(user_id, service_key, resource)


def _run_source_sync_core(user_id: str, service_key: str, resource: str) -> dict | None:
    user = User.objects(id=user_id).first()
    if user is None:
        return None
    config = current_app.config
    result = delta_driver.run_source(user, service_key, resource, config=config)
    # Phase 2: enrich anything this pass persisted (bounded, idempotent).
    _enrich_batch_core(user_id, config.get("KNOWLEDGE_ENRICH_BATCH", 50))
    return result


@celery.task(name="app.tasks.enrich_batch")
def enrich_batch(user_id: str, limit: int = 50) -> int:
    return _enrich_batch_core(user_id, limit)


def _enrich_batch_core(user_id: str, limit: int = 50) -> int:
    config = current_app.config
    # Pick up anything not fully processed: never-enriched items AND items that
    # were enriched but not embedded (e.g. embedding hit a transient 429), so a
    # transient failure doesn't permanently leave an item out of semantic search.
    pending = (
        KnowledgeItem.objects(user_id=user_id, is_deleted=False)
        .filter(Q(enriched=False) | Q(embedded=False))
        .order_by("-item_timestamp")
        .limit(limit)
    )
    count = 0
    for item in pending:
        ingest.enrich_item(config, item)
        count += 1
    return count


def _jitter_seconds(user_id: str, service_key: str, span: int = 120) -> int:
    """Deterministic per-(user,source) jitter so a shared Beat tick doesn't
    stampede token refreshes. (No RNG — stable across restarts.)"""
    return abs(hash(f"{user_id}:{service_key}")) % max(1, span)


@celery.task(name="app.tasks.enqueue_due_syncs")
def enqueue_due_syncs() -> dict:
    config = current_app.config
    if not config.get("KNOWLEDGE_SYNC_ENABLED"):
        return {"enqueued": 0, "reason": "disabled"}

    # Imported lazily to avoid a circular import (sync_queue imports this module).
    from app.tasks import sync_queue

    now = utcnow()
    period = config.get("KNOWLEDGE_SYNC_PERIOD_SECONDS", 900)
    enqueued = 0
    for account in ConnectedAccount.objects(connection_status=CONNECTION_ACTIVE):
        user = User.objects(id=account.user_id).first()
        if user is None:
            continue
        for service_key, resource in discovery.eligible_sources(user):
            state = delta_driver.get_or_create_state(str(user.id), service_key, resource)
            # MongoEngine returns naive UTC datetimes on load (BSON drops tzinfo),
            # while `now` is tz-aware — normalize before comparing (same pattern as
            # travel_planner._aware / password_service._aware).
            next_run_at = state.next_run_at
            if next_run_at and next_run_at.tzinfo is None:
                next_run_at = next_run_at.replace(tzinfo=timezone.utc)
            if next_run_at and next_run_at > now:
                continue  # not due yet (covers throttled back-off too)
            state.next_run_at = now + timedelta(seconds=period + _jitter_seconds(str(user.id), service_key))
            state.save()
            sync_queue.enqueue_source_sync(str(user.id), service_key, resource)
            enqueued += 1
    return {"enqueued": enqueued}
