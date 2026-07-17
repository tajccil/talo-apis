"""Enqueue LLM work as an ``AsyncJob``, dispatching to a Celery worker when the
queue is enabled — or running it inline when it isn't (or when Redis/the broker
is unreachable). The inline fallback mirrors the Qdrant/vector-search
"degrade to a working no-frills path when the backend is down" convention, so the
app keeps functioning wherever Redis hasn't been deployed yet.
"""
from __future__ import annotations

import logging

from flask import current_app
from kombu.exceptions import OperationalError as BrokerOperationalError

from app.models import JOB_QUEUED, AsyncJob
from app.tasks import llm_tasks

log = logging.getLogger(__name__)

# Broker/transport failures that mean "Redis isn't reachable" -> run inline.
# (Task-internal errors are NOT caught here, so eager mode never double-runs.)
_BROKER_ERRORS = (BrokerOperationalError, OSError)


def enqueue_llm(kind: str, user, request: dict, conversation_id: str | None = None) -> AsyncJob:
    """Create an AsyncJob and start it. Returns the job:

    - queue enabled + broker reachable -> dispatched to a worker; job is ``queued``.
    - queue disabled / broker down     -> run inline now; job is already terminal.
    """
    job = AsyncJob(
        user_id=str(user.id),
        kind=kind,
        conversation_id=conversation_id or (request or {}).get("conversation_id"),
        request=request or {},
        status=JOB_QUEUED,
    )
    job.add_log("queued")
    job.save()
    job_id = str(job.id)

    if not current_app.config.get("QUEUE_ENABLED", True):
        llm_tasks.run_job_inline(job_id)
        return _reload(job, job_id)

    try:
        llm_tasks.run_llm_job.delay(job_id)
    except _BROKER_ERRORS as exc:
        log.warning("queue broker unreachable, running job %s inline: %s", job_id, exc)
        llm_tasks.run_job_inline(job_id)

    return _reload(job, job_id)


def _reload(job: AsyncJob, job_id: str) -> AsyncJob:
    fresh = AsyncJob.objects(id=job_id).first()
    return fresh or job
