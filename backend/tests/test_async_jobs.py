"""Async job queue: model, enqueue/degradation, status/cancel API, retry
classification, and the Celery eager path.

The suite runs with ``QUEUE_ENABLED=False`` (ConftestConfig inherits TestConfig),
so ``enqueue_llm`` executes inline — no Redis/broker needed. One test flips
``QUEUE_ENABLED=True`` to exercise the Celery dispatch path in eager mode (still
no broker). LLM assist is off in tests, so ``collect()`` routes deterministically.
"""
from __future__ import annotations

import pytest
from requests.exceptions import ConnectionError as ReqConnError
from requests.exceptions import Timeout

from app.integrations.core.circuit_breaker import CircuitOpenError
from app.integrations.core.permission_policy import UpstreamServiceError
from app.models import (
    JOB_CANCELLED,
    JOB_COMPLETED,
    JOB_KIND_CHAT,
    JOB_KIND_COLLECT,
    JOB_QUEUED,
    AsyncJob,
)
from app.tasks import llm_tasks
from app.tasks import queue as job_queue


@pytest.fixture()
def user(make_user):
    return make_user(email="jobs@example.com")


# --- model ------------------------------------------------------------------
def test_async_job_defaults_and_public_dict(app, user):
    job = AsyncJob(user_id=str(user.id), kind=JOB_KIND_COLLECT, request={"message": "hi"})
    job.save()
    assert job.status == JOB_QUEUED
    assert job.progress == 0
    assert job.cancel_requested is False
    pub = job.to_public_dict()
    assert pub["job_id"] == str(job.id)
    assert pub["status"] == JOB_QUEUED
    assert pub["result"] is None
    assert set(pub) >= {"job_id", "kind", "status", "progress", "created_at"}


def test_async_job_is_terminal():
    assert not AsyncJob(status=JOB_QUEUED).is_terminal
    assert AsyncJob(status=JOB_COMPLETED).is_terminal
    assert AsyncJob(status=JOB_CANCELLED).is_terminal


# --- enqueue (inline degradation, the default in tests) ---------------------
def test_enqueue_runs_inline_when_queue_disabled(app, user):
    assert app.config["QUEUE_ENABLED"] is False
    job = job_queue.enqueue_llm(
        JOB_KIND_COLLECT, user, {"message": "what is the weather in Bengaluru", "state": None}
    )
    assert job.status == JOB_COMPLETED
    assert isinstance(job.result, dict) and "matched" in job.result
    assert job.finished_at is not None


def test_enqueue_chat_kind_runs_stream_reply_inline(app, user):
    job = job_queue.enqueue_llm(JOB_KIND_CHAT, user, {"message": "what is the weather in Bengaluru"})
    assert job.status == JOB_COMPLETED
    assert isinstance(job.result, dict) and "matched" in job.result


# --- HTTP: POST /api/automation/collect/async -------------------------------
def test_collect_async_requires_auth(client):
    r = client.post("/api/automation/collect/async", json={"message": "hi"})
    assert r.status_code == 401


def test_collect_async_rejects_blank_message(client, user, auth_headers):
    r = client.post("/api/automation/collect/async", json={"message": "  "}, headers=auth_headers(user))
    assert r.status_code == 400
    assert r.get_json()["error"] == "bad_request"


def test_collect_async_returns_job_then_pollable(client, user, auth_headers):
    r = client.post(
        "/api/automation/collect/async",
        json={"message": "what is the weather in Bengaluru", "state": None},
        headers=auth_headers(user),
    )
    assert r.status_code == 202
    body = r.get_json()
    assert body["job_id"] and body["status"] in (JOB_QUEUED, JOB_COMPLETED)

    got = client.get(f"/api/jobs/{body['job_id']}", headers=auth_headers(user))
    assert got.status_code == 200
    job = got.get_json()
    assert job["status"] == JOB_COMPLETED  # inline in tests
    assert job["result"] is not None and "matched" in job["result"]


# --- HTTP: GET /api/jobs/<id> ownership + 404 -------------------------------
def test_get_job_unknown_is_404(client, user, auth_headers):
    assert client.get("/api/jobs/not-an-id", headers=auth_headers(user)).status_code == 404


def test_get_job_is_scoped_to_owner(client, make_user, auth_headers):
    owner = make_user(email="owner@example.com")
    other = make_user(email="other@example.com")
    job = AsyncJob(user_id=str(owner.id), kind=JOB_KIND_COLLECT, request={}).save()
    # Owner sees it; another user gets 404 (not 403 — existence isn't leaked).
    assert client.get(f"/api/jobs/{job.id}", headers=auth_headers(owner)).status_code == 200
    assert client.get(f"/api/jobs/{job.id}", headers=auth_headers(other)).status_code == 404


# --- HTTP: DELETE /api/jobs/<id> cancellation -------------------------------
def test_cancel_sets_flag_on_live_job(client, user, auth_headers):
    job = AsyncJob(user_id=str(user.id), kind=JOB_KIND_COLLECT, request={}, status=JOB_QUEUED).save()
    r = client.delete(f"/api/jobs/{job.id}", headers=auth_headers(user))
    assert r.status_code == 200 and r.get_json()["cancelled"] is True
    job.reload()
    assert job.cancel_requested is True


def test_worker_honors_cancellation_before_running(app, user):
    job = AsyncJob(
        user_id=str(user.id), kind=JOB_KIND_COLLECT, request={"message": "hi"},
        status=JOB_QUEUED, cancel_requested=True,
    ).save()
    llm_tasks.run_job_inline(str(job.id))
    job.reload()
    assert job.status == JOB_CANCELLED


# --- retry classification ---------------------------------------------------
@pytest.mark.parametrize("exc,transient", [
    (Timeout("read timed out"), True),
    (ReqConnError("refused"), True),
    (CircuitOpenError("open"), True),
    (UpstreamServiceError("boom", upstream_status=503), True),
    (UpstreamServiceError("rate", upstream_status=429), True),
    (UpstreamServiceError("bad", upstream_status=400), False),
    (ValueError("nope"), False),
])
def test_is_transient_classification(exc, transient):
    assert llm_tasks._is_transient(exc) is transient


# --- Celery dispatch path (eager, no broker) --------------------------------
def test_enqueue_dispatches_via_celery_when_enabled(app, user, monkeypatch):
    """With the queue enabled + Celery eager, enqueue dispatches through the task
    (not the inline helper) and the job still completes."""
    monkeypatch.setitem(app.config, "QUEUE_ENABLED", True)
    called = {"inline": False}
    real_inline = llm_tasks.run_job_inline
    monkeypatch.setattr(
        llm_tasks, "run_job_inline",
        lambda jid: called.__setitem__("inline", True) or real_inline(jid),
    )
    job = job_queue.enqueue_llm(JOB_KIND_COLLECT, user, {"message": "what is the weather in Bengaluru"})
    assert job.status == JOB_COMPLETED
    assert called["inline"] is False  # went through the Celery task, not the fallback
