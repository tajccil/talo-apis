"""The Celery application that runs LLM jobs off the HTTP workers.

Two processes import this module:

* the **web** process (gunicorn) calls ``init_celery(app)`` from the Flask app
  factory to sync broker/eager settings, then uses ``celery`` only to *dispatch*
  tasks (``.delay()``) — dispatching never needs a Flask app context.
* the **worker** process starts with ``celery -A app.tasks.celery_app.celery
  worker`` — it imports this module directly (no Flask factory), so the module
  must be usable from env alone.

``FlaskTask`` gives every task a Flask app context so tasks can use
``current_app``, models and connectors unchanged (mirrors how the orchestrator's
thread pool pushes an app context per worker in ``orchestrator/engine.py``). In
eager mode (tests) the task runs inside the caller's existing app context, so the
test's mongomock/config is used rather than a second app.
"""
from __future__ import annotations

import os

from celery import Celery, Task
from flask import has_app_context

_DEFAULT_REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

# Lazily-built full Flask app used ONLY when a task runs with no ambient app
# context (i.e. in the real worker process). Built lazily so importing this
# module never re-enters the app factory (avoids an import cycle).
_worker_app = None


def _get_worker_app():
    global _worker_app
    if _worker_app is None:
        from app import create_app

        _worker_app = create_app()
    return _worker_app


class FlaskTask(Task):
    """Run each task inside a Flask app context.

    If one is already active (eager mode / a test request), reuse it so config
    and the DB connection match the caller. Otherwise (a real worker) push the
    lazily-built app's context.
    """

    def __call__(self, *args, **kwargs):
        if has_app_context():
            return self.run(*args, **kwargs)
        with _get_worker_app().app_context():
            return self.run(*args, **kwargs)


celery = Celery("talo", task_cls=FlaskTask)
celery.conf.update(
    broker_url=_DEFAULT_REDIS_URL,
    result_backend=_DEFAULT_REDIS_URL,
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    # LLM jobs run on the dedicated "llm" queue, whose worker sets
    # --concurrency=MAX_CONCURRENT_LLM — that's how the concurrency cap is
    # enforced. Everything else uses "default". The worker consumes both
    # (celery ... -Q llm,default).
    task_default_queue="default",
    task_routes={
        "app.tasks.run_llm_job": {"queue": "llm"},
        # Background knowledge sync runs on its own queue so slow delta pulls +
        # LLM enrichment never starve interactive chat jobs on the "llm" queue.
        # The worker consumes it with: celery ... -Q llm,default,sync
        "app.tasks.run_source_sync": {"queue": "sync"},
        "app.tasks.enrich_batch": {"queue": "sync"},
        "app.tasks.enqueue_due_syncs": {"queue": "default"},
    },
    # Celery Beat: periodically scan for due per-user/source syncs. The task
    # itself is a no-op unless KNOWLEDGE_SYNC_ENABLED, and Beat only runs if a
    # `celery beat` process is started, so this is inert by default.
    beat_schedule={
        "knowledge-sync-dispatch": {
            "task": "app.tasks.enqueue_due_syncs",
            "schedule": float(os.getenv("KNOWLEDGE_SYNC_INTERVAL_SECONDS", "300")),
        },
    },
    # Enforce the LLM concurrency cap honestly: never prefetch more than one job
    # per worker slot, and only ack after completion so a killed worker's job is
    # redelivered rather than lost.
    worker_prefetch_multiplier=1,
    task_acks_late=True,
    task_track_started=True,
    # A hard ceiling so a wedged Gemini call can't pin a worker slot forever
    # (defence in depth on top of the per-request LLM timeout).
    task_soft_time_limit=int(os.getenv("QUEUE_TIMEOUT", "60")) + 30,
    task_time_limit=int(os.getenv("QUEUE_TIMEOUT", "60")) + 60,
)


def init_celery(app) -> Celery:
    """Sync the Celery instance with the Flask app's config. Called from the app
    factory so tests (eager) and prod (real broker) both configure the SAME
    module-level ``celery`` object. Idempotent."""
    app.config.setdefault("MAX_CONCURRENT_LLM", 5)
    celery.conf.update(
        broker_url=app.config.get("REDIS_URL", _DEFAULT_REDIS_URL),
        result_backend=app.config.get("REDIS_URL", _DEFAULT_REDIS_URL),
        task_always_eager=bool(app.config.get("CELERY_TASK_ALWAYS_EAGER", False)),
        task_eager_propagates=bool(app.config.get("CELERY_TASK_EAGER_PROPAGATES", False)),
    )
    return celery


# Import task modules at the bottom (so `celery` is already defined when they do
# `from app.tasks.celery_app import celery`). This registers the tasks whenever
# this module is imported — critically for the worker started via
# `celery -A app.tasks.celery_app.celery`, which never calls init_celery().
from app.tasks import llm_tasks  # noqa: E402,F401
from app.tasks import sync_tasks  # noqa: E402,F401
