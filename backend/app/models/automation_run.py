"""One execution of an automation workflow, for history and debugging."""
from __future__ import annotations

from mongoengine import DateTimeField, Document, StringField

from app.models.types import utcnow

RUN_PENDING = "pending"
RUN_RUNNING = "running"
RUN_AWAITING_APPROVAL = "awaiting_approval"
RUN_SUCCEEDED = "succeeded"
RUN_FAILED = "failed"
RUN_REJECTED = "rejected"


class AutomationRun(Document):
    meta = {
        "collection": "automation_runs",
        "indexes": ["workflow_id", "-started_at"],
    }

    workflow_id = StringField(required=True)
    status = StringField(required=True, default=RUN_PENDING, max_length=30)
    input_summary = StringField()
    output_summary = StringField()
    started_at = DateTimeField(default=utcnow)
    completed_at = DateTimeField()
    error_message = StringField()

    def to_public_dict(self) -> dict:
        return {
            "id": str(self.id),
            "workflow_id": self.workflow_id,
            "status": self.status,
            "input_summary": self.input_summary,
            "output_summary": self.output_summary,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
            "error_message": self.error_message,
        }
