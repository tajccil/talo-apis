"""The actual LLM work, runnable two ways:

* ``run_llm_job`` — the Celery task the worker executes (with retry on transient
  failures), dispatched by ``queue.enqueue_llm`` when the queue is enabled.
* ``run_job_inline`` — the same work run synchronously in the current process,
  used when the queue is disabled or Redis is unreachable (degradation path).

Both share ``_run_core`` so the behavior is identical; only the retry/backoff
wrapper differs. All work reuses the existing ``collect_service.collect`` — no
prompt/routing logic is reimplemented here; this module only moves *where* that
blocking call runs.
"""
from __future__ import annotations

import logging

from flask import current_app
from requests.exceptions import ConnectionError as RequestsConnectionError
from requests.exceptions import Timeout as RequestsTimeout

from app.automation import collect_service
from app.integrations.core.circuit_breaker import CircuitOpenError
from app.integrations.core.permission_policy import UpstreamServiceError
from app.models import (
    JOB_CANCELLED,
    JOB_COMPLETED,
    JOB_FAILED,
    JOB_KIND_CHAT,
    JOB_RUNNING,
    AsyncJob,
    User,
)
from app.models.types import utcnow
from app.tasks import events
from app.tasks.celery_app import celery

log = logging.getLogger(__name__)


def _is_transient(exc: Exception) -> bool:
    """Transient => safe to retry (network blip, upstream 5xx/429, open circuit).
    Terminal => never retry (validation/auth/programming errors)."""
    if isinstance(exc, (RequestsTimeout, RequestsConnectionError, CircuitOpenError)):
        return True
    if isinstance(exc, UpstreamServiceError):
        # IntegrationError stashes kwargs (incl. upstream_status) in `.extra`.
        status = (getattr(exc, "extra", None) or {}).get("upstream_status")
        return status is None or status == 429 or status >= 500
    return False


def _load_job(job_id: str) -> AsyncJob | None:
    try:
        return AsyncJob.objects(id=job_id).first()
    except Exception:  # noqa: BLE001 - malformed id => treat as missing
        return None


def _mark_cancelled(job: AsyncJob) -> None:
    job.status = JOB_CANCELLED
    job.finished_at = utcnow()
    job.add_log("cancelled")
    job.save()
    events.publish(str(job.id), events.EVENT_CANCELLED, {})
    events.finish(str(job.id), JOB_CANCELLED)


def _mark_failed(job_id: str, message: str) -> None:
    job = _load_job(job_id)
    if job is None or job.is_terminal:
        return
    job.status = JOB_FAILED
    job.error = message
    job.finished_at = utcnow()
    job.add_log(f"failed: {message[:200]}")
    job.save()
    events.publish(job_id, events.EVENT_ERROR, {"error": "job_failed", "message": message})
    events.finish(job_id, JOB_FAILED)


def _bump_retry(job_id: str) -> None:
    job = _load_job(job_id)
    if job is not None:
        job.retry_count = (job.retry_count or 0) + 1
        job.save()


def _run_core(job_id: str) -> None:
    """Execute one job. Raises on failure so the caller can classify/retry."""
    job = _load_job(job_id)
    if job is None or job.is_terminal:
        return
    if job.cancel_requested:
        _mark_cancelled(job)
        return

    user = User.objects(id=job.user_id).first()
    if user is None:
        # Terminal: nothing to retry.
        _mark_failed(job_id, "user_not_found")
        return

    job.status = JOB_RUNNING
    job.started_at = job.started_at or utcnow()
    job.progress = 10
    job.add_log("running")
    job.save()

    if job.kind == JOB_KIND_CHAT:
        _run_chat(job_id, job, user)
        return

    events.publish(job_id, events.EVENT_STARTED, {"kind": job.kind})
    events.publish(job_id, events.EVENT_THINKING, {})

    req = job.request or {}
    result = collect_service.collect(
        user,
        current_app.config,
        req.get("message", ""),
        req.get("state"),
        conversation_id=req.get("conversation_id") or job.conversation_id,
        user_location=req.get("user_location"),
        attachment_ids=req.get("attachment_ids"),
        timezone=req.get("timezone"),
        client_ip=req.get("client_ip"),
    )

    # Cooperative cancellation: if the client cancelled while we were working,
    # honor it instead of recording a result.
    job = _load_job(job_id)
    if job is None or job.is_terminal:
        return
    if job.cancel_requested:
        _mark_cancelled(job)
        return

    job.status = JOB_COMPLETED
    job.result = result
    job.progress = 100
    job.finished_at = utcnow()
    job.add_log("completed")
    job.save()
    events.publish(job_id, events.EVENT_DONE, {"result": result})
    events.finish(job_id, JOB_COMPLETED)


def _run_chat(job_id: str, job, user) -> None:
    """Streaming-chat turn on the worker: drive the SAME ``stream_reply`` generator
    the in-process endpoint uses and forward each event to the job's pub/sub
    channel VERBATIM (``meta``/``chunk``/``done``/``saved``/``error`` — the exact
    contract the frontend consumes). ``stream_reply`` also persists the assistant
    message + triggers post-turn memory work, unchanged, since the worker has a
    full app context. The final result is stored so a late/absent subscriber can
    still read it via ``GET /api/jobs/<id>``."""
    req = job.request or {}
    result: dict = {}
    errored = False
    for event, payload in collect_service.stream_reply(
        user,
        current_app.config,
        req.get("message", ""),
        req.get("state"),
        conversation_id=req.get("conversation_id") or job.conversation_id,
        user_location=req.get("user_location"),
        attachment_ids=req.get("attachment_ids"),
        timezone=req.get("timezone"),
        client_ip=req.get("client_ip"),
    ):
        events.publish(job_id, event, payload)
        if event == "done" and isinstance(payload, dict):
            result = payload
        elif event == "error":
            errored = True

    job = _load_job(job_id)
    if job is None or job.is_terminal:
        return
    status = JOB_FAILED if errored else JOB_COMPLETED
    job.status = status
    job.result = result
    job.progress = 100
    job.finished_at = utcnow()
    job.add_log(status)
    if errored:
        job.error = (result or {}).get("message") or "generation_failed"
    job.save()
    events.finish(job_id, status)


def run_job_inline(job_id: str) -> None:
    """Run a job synchronously in the current process (queue disabled / Redis
    down). Retries transient failures without backoff sleeps so we never block a
    request thread longer than necessary."""
    max_retries = int(current_app.config.get("JOB_RETRIES", 3))
    attempt = 0
    while True:
        try:
            _run_core(job_id)
            return
        except Exception as exc:  # noqa: BLE001
            if _is_transient(exc) and attempt < max_retries:
                attempt += 1
                _bump_retry(job_id)
                log.warning("job %s transient failure (inline retry %s): %s", job_id, attempt, exc)
                continue
            log.exception("job %s failed", job_id)
            _mark_failed(job_id, str(exc))
            return


@celery.task(bind=True, name="app.tasks.run_llm_job")
def run_llm_job(self, job_id: str):
    """Celery entry point. Retries transient failures with exponential backoff up
    to JOB_RETRIES; marks the job failed on a terminal error or once retries are
    exhausted."""
    try:
        _run_core(job_id)
    except Exception as exc:  # noqa: BLE001
        max_retries = int(current_app.config.get("JOB_RETRIES", 3))
        if _is_transient(exc) and self.request.retries < max_retries:
            _bump_retry(job_id)
            events.publish(job_id, events.EVENT_PROGRESS, {"retrying": self.request.retries + 1})
            raise self.retry(exc=exc, countdown=min(2 ** self.request.retries, 30), max_retries=max_retries)
        log.exception("job %s failed", job_id)
        _mark_failed(job_id, str(exc))
