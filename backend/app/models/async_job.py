"""A single async unit of LLM work, offloaded off the HTTP request path.

The HTTP API enqueues a job (status ``queued``) and returns immediately; a Celery
worker picks it up, runs the (blocking, ~20s) Gemini work, streams progress over
Redis pub/sub, and writes the final ``result`` here. Clients poll
``GET /api/jobs/<id>`` or subscribe to ``GET /api/jobs/<id>/stream``.

State lives entirely in this document (like ``OrchestrationRun``), so a job is
inspectable after a worker restart and the worker layer stays stateless.
"""
from __future__ import annotations

from mongoengine import (
    BooleanField,
    DateTimeField,
    DictField,
    Document,
    IntField,
    ListField,
    StringField,
)

from app.models.types import utcnow

# What kind of work the job runs (drives which handler the worker calls).
JOB_KIND_COLLECT = "collect"
JOB_KIND_CHAT = "chat"
JOB_KIND_ORCHESTRATE = "orchestrate"

# Lifecycle. queued -> running -> completed|failed; cancelled is terminal too.
JOB_QUEUED = "queued"
JOB_RUNNING = "running"
JOB_COMPLETED = "completed"
JOB_FAILED = "failed"
JOB_CANCELLED = "cancelled"

_TERMINAL_STATUSES = (JOB_COMPLETED, JOB_FAILED, JOB_CANCELLED)


class AsyncJob(Document):
    meta = {
        "collection": "async_jobs",
        "indexes": ["user_id", "-created_at", ("user_id", "status")],
    }

    # Ownership + context. user_id holds str(user.id), matching every other model.
    user_id = StringField(required=True)
    conversation_id = StringField()
    kind = StringField(
        required=True,
        default=JOB_KIND_COLLECT,
        choices=(JOB_KIND_COLLECT, JOB_KIND_CHAT, JOB_KIND_ORCHESTRATE),
    )
    status = StringField(
        required=True,
        default=JOB_QUEUED,
        choices=(JOB_QUEUED, JOB_RUNNING, JOB_COMPLETED, JOB_FAILED, JOB_CANCELLED),
    )
    progress = IntField(min_value=0, max_value=100, default=0)
    # The request payload the worker replays (message, state, user_location, etc.).
    request = DictField()
    # The final result envelope (same shape /collect returns) once completed.
    result = DictField()
    error = StringField()
    retry_count = IntField(min_value=0, default=0)
    # Cooperative cancellation: the API sets this; the worker checks it between
    # steps and stops, marking the job cancelled.
    cancel_requested = BooleanField(default=False)
    # Structured, human-readable trace of the job's lifecycle for debugging.
    logs = ListField(StringField(max_length=2000))
    created_at = DateTimeField(default=utcnow)
    started_at = DateTimeField()
    finished_at = DateTimeField()

    @property
    def is_terminal(self) -> bool:
        return self.status in _TERMINAL_STATUSES

    def add_log(self, message: str) -> None:
        """Append a lifecycle log line (bounded so a runaway job can't grow
        unbounded). Caller is responsible for saving."""
        self.logs.append(message)
        if len(self.logs) > 200:
            self.logs = self.logs[-200:]

    def to_public_dict(self) -> dict:
        return {
            "job_id": str(self.id),
            "kind": self.kind,
            "conversation_id": self.conversation_id,
            "status": self.status,
            "progress": self.progress,
            "result": self.result or None,
            "error": self.error,
            "retry_count": self.retry_count,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
        }
