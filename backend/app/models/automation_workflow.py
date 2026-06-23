"""A saved, generic automation. Not coupled to any business domain.

`trigger_config` and `action_config` are free-form dicts so any connector/tool
can be referenced without schema changes to this collection.
"""
from __future__ import annotations

from mongoengine import BooleanField, DateTimeField, DictField, Document, StringField

from app.models.types import utcnow

TRIGGER_MANUAL = "manual"
TRIGGER_SCHEDULE = "schedule"
TRIGGER_EVENT = "event"


class AutomationWorkflow(Document):
    meta = {
        "collection": "automation_workflows",
        "indexes": ["user_id", "-created_at"],
    }

    user_id = StringField(required=True)
    name = StringField(required=True, max_length=255)
    natural_language_goal = StringField()
    enabled = BooleanField(required=True, default=False)
    trigger_type = StringField(required=True, default=TRIGGER_MANUAL, max_length=50)
    trigger_config = DictField(default=dict)
    action_config = DictField(default=dict)
    created_at = DateTimeField(default=utcnow)
    updated_at = DateTimeField(default=utcnow)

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
