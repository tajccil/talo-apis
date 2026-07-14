"""A multi-task orchestration run: one user message decomposed into several
ordered tool calls (see ``app/automation/orchestrator``).

Persisted (rather than held in memory) because the frontend advances a run
through repeated short-lived HTTP requests (poll-based progress, not a
long-lived streamed connection — see the orchestrator package docstring for
why), and the backend runs multiple stateless gunicorn worker processes.
"""
from __future__ import annotations

from mongoengine import DateTimeField, DictField, Document, ListField, StringField

from app.models.types import utcnow

RUN_PLANNING = "planning"
RUN_RUNNING = "running"
RUN_AWAITING_CONFIRMATION = "awaiting_confirmation"
# A task is missing a required detail (e.g. a Meet with no invitee). The run
# pauses here and waits for the user to supply it via /orchestrate/<id>/provide,
# keeping everything else it already knows — see the engine's provide_input().
RUN_AWAITING_INPUT = "awaiting_input"
RUN_DONE = "done"

# Per-task status values, stored inside each ``tasks`` dict.
TASK_PENDING = "pending"
TASK_AWAITING_CONFIRMATION = "awaiting_confirmation"
TASK_AWAITING_INPUT = "awaiting_input"
TASK_RUNNING = "running"
TASK_DONE = "done"
TASK_FAILED = "failed"
TASK_SKIPPED = "skipped"


class OrchestrationRun(Document):
    meta = {
        "collection": "orchestration_runs",
        "indexes": ["user_id", "-created_at"],
    }

    user_id = StringField(required=True)
    conversation_id = StringField()
    message = StringField(required=True)
    # Each task: {id, summary, intent, tool, depends_on: [id,...], collected,
    # payload, status, result, error, sensitive, confirmed}.
    tasks = ListField(DictField())
    status = StringField(required=True, default=RUN_PLANNING)
    created_at = DateTimeField(default=utcnow)
    updated_at = DateTimeField(default=utcnow)

    def to_public_dict(self) -> dict:
        return {
            "run_id": str(self.id),
            "conversation_id": self.conversation_id,
            "message": self.message,
            "status": self.status,
            "tasks": [
                {
                    "id": t.get("id"),
                    "summary": t.get("summary"),
                    "tool": t.get("tool"),
                    "depends_on": t.get("depends_on") or [],
                    "status": t.get("status"),
                    "result": t.get("result"),
                    "error": t.get("error"),
                    "sensitive": bool(t.get("sensitive")),
                    # Present only while a task is awaiting_input: the missing
                    # detail(s) to ask for, plus a ready-to-show phrasing.
                    "questions": t.get("questions") or [],
                    "ask": t.get("ask"),
                }
                for t in (self.tasks or [])
            ],
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
