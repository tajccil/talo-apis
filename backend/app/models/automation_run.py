"""One execution of an automation workflow, for history and debugging."""
from __future__ import annotations

import uuid

from app.extensions import db
from app.models.types import GUID, utcnow

RUN_PENDING = "pending"
RUN_RUNNING = "running"
RUN_AWAITING_APPROVAL = "awaiting_approval"
RUN_SUCCEEDED = "succeeded"
RUN_FAILED = "failed"
RUN_REJECTED = "rejected"


class AutomationRun(db.Model):
    __tablename__ = "automation_runs"

    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    workflow_id = db.Column(
        GUID(), db.ForeignKey("automation_workflows.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status = db.Column(db.String(30), nullable=False, default=RUN_PENDING)
    input_summary = db.Column(db.Text)
    output_summary = db.Column(db.Text)
    started_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    completed_at = db.Column(db.DateTime(timezone=True))
    error_message = db.Column(db.Text)

    def to_public_dict(self) -> dict:
        return {
            "id": str(self.id),
            "workflow_id": str(self.workflow_id),
            "status": self.status,
            "input_summary": self.input_summary,
            "output_summary": self.output_summary,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
            "error_message": self.error_message,
        }
