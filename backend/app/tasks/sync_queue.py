"""Dispatch background sync work to a Celery worker, degrading to inline
execution when the queue is disabled or the broker is unreachable — the same
contract as :mod:`app.tasks.queue` for LLM jobs and the Qdrant/vector-search
"work without the optional backend" convention.
"""
from __future__ import annotations

import logging

from flask import current_app
from kombu.exceptions import OperationalError as BrokerOperationalError

from app.integrations.sync import discovery
from app.tasks import sync_tasks

log = logging.getLogger(__name__)

_BROKER_ERRORS = (BrokerOperationalError, OSError)


def enqueue_source_sync(user_id: str, service_key: str, resource: str) -> None:
    """Enqueue one resource's sync, or run it inline if the broker is down."""
    if not current_app.config.get("QUEUE_ENABLED", True):
        sync_tasks.run_source_sync_inline(user_id, service_key, resource)
        return
    try:
        sync_tasks.run_source_sync.delay(user_id, service_key, resource)
    except _BROKER_ERRORS as exc:
        log.warning("sync queue broker unreachable, running %s/%s inline: %s", service_key, resource, exc)
        sync_tasks.run_source_sync_inline(user_id, service_key, resource)


def enqueue_initial_sync(user) -> int:
    """Kick off a backfill for every source a user is eligible to sync — called
    right after an account connects/grants a scope. No-op unless the feature is
    enabled. Returns the number of sources enqueued."""
    if not current_app.config.get("KNOWLEDGE_SYNC_ENABLED"):
        return 0
    sources = discovery.eligible_sources(user)
    for service_key, resource in sources:
        enqueue_source_sync(str(user.id), service_key, resource)
    return len(sources)
