"""A saved, generic automation. Not coupled to any business domain.

`trigger_config` and `action_config` are free-form JSON so any connector/tool
can be referenced without schema changes to this table.
"""
from __future__ import annotations

import uuid

from app.extensions import db
from app.models.types import GUID, utcnow

TRIGGER_MANUAL = "manual"
TRIGGER_SCHEDULE = "schedule"
TRIGGER_EVENT = "event"


class AutomationWorkflow(db.Model):
    __tablename__ = "automation_workflows"

    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    user_id = db.Column(GUID(), db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(255), nullable=False)
    natural_language_goal = db.Column(db.Text)
    enabled = db.Column(db.Boolean, nullable=False, default=False)
    trigger_type = db.Column(db.String(50), nullable=False, default=TRIGGER_MANUAL)
    trigger_config = db.Column(db.JSON, nullable=False, default=dict)
    action_config = db.Column(db.JSON, nullable=False, default=dict)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    runs = db.relationship(
        "AutomationRun", backref="workflow", cascade="all, delete-orphan", lazy="selectin"
    )

    def to_public_dict(self) -> dict:
        return {
            "id": str(self.id),
            "name": self.name,
            "natural_language_goal": self.natural_language_goal,
            "enabled": self.enabled,
            "trigger_type": self.trigger_type,
            "trigger_config": self.trigger_config,
            "action_config": self.action_config,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
