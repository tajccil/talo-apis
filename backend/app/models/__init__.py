"""Model package. Import all documents so MongoEngine registers them."""
from __future__ import annotations

from app.models.audit_log import AuditLog
from app.models.automation_run import (
    RUN_AWAITING_APPROVAL,
    RUN_FAILED,
    RUN_PENDING,
    RUN_REJECTED,
    RUN_RUNNING,
    RUN_SUCCEEDED,
    AutomationRun,
)
from app.models.automation_workflow import (
    TRIGGER_EVENT,
    TRIGGER_MANUAL,
    TRIGGER_SCHEDULE,
    AutomationWorkflow,
)
from app.models.chat_attachment import (
    ATTACHMENT_DONE,
    ATTACHMENT_FAILED,
    ATTACHMENT_PROCESSING,
    ATTACHMENT_QUEUED,
    ChatAttachment,
)
from app.models.chat_message import ROLE_ASSISTANT, ROLE_USER, ChatMessage
from app.models.conversation import Conversation
from app.models.ios_synced_event import IosSyncedEvent
from app.models.connected_account import (
    CONNECTION_ACTIVE,
    CONNECTION_EXPIRED,
    CONNECTION_REVOKED,
    ConnectedAccount,
)
from app.models.user import User

__all__ = [
    "User",
    "ConnectedAccount",
    "ChatAttachment",
    "ATTACHMENT_QUEUED",
    "ATTACHMENT_PROCESSING",
    "ATTACHMENT_DONE",
    "ATTACHMENT_FAILED",
    "Conversation",
    "ChatMessage",
    "IosSyncedEvent",
    "ROLE_USER",
    "ROLE_ASSISTANT",
    "AutomationWorkflow",
    "AutomationRun",
    "AuditLog",
    "CONNECTION_ACTIVE",
    "CONNECTION_EXPIRED",
    "CONNECTION_REVOKED",
    "TRIGGER_MANUAL",
    "TRIGGER_SCHEDULE",
    "TRIGGER_EVENT",
    "RUN_PENDING",
    "RUN_RUNNING",
    "RUN_AWAITING_APPROVAL",
    "RUN_SUCCEEDED",
    "RUN_FAILED",
    "RUN_REJECTED",
]
