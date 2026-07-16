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
from app.models.conversation_embedding import ConversationEmbedding
from app.models.conversation_summary import ConversationSummary
from app.models.ios_synced_event import IosSyncedEvent
from app.models.token_lock import TokenLock
from app.models.orchestration_run import (
    RUN_AWAITING_CONFIRMATION,
    RUN_DONE,
    RUN_PLANNING,
    RUN_RUNNING as ORCH_RUN_RUNNING,
    TASK_AWAITING_CONFIRMATION,
    TASK_DONE,
    TASK_FAILED,
    TASK_PENDING,
    TASK_RUNNING,
    TASK_SKIPPED,
    OrchestrationRun,
)
from app.models.connected_account import (
    CONNECTION_ACTIVE,
    CONNECTION_EXPIRED,
    CONNECTION_REVOKED,
    ConnectedAccount,
)
from app.models.erasure_audit import EVENT_ACCOUNT_ERASED, ErasureAudit
from app.models.family_member import (
    RELATIONSHIP_CHILD,
    RELATIONSHIP_OTHER,
    RELATIONSHIP_PARTNER,
    FamilyMember,
)
from app.models.profile import DEFAULT_COUNTRY_CODE, DEFAULT_LOCALE, Profile
from app.models.user import User
from app.models.user_location import UserLocation
from app.models.user_memory import (
    SOURCE_EXTRACTED,
    SOURCE_MANUAL,
    STATUS_ACTIVE,
    STATUS_SUPERSEDED,
    UserMemory,
)

__all__ = [
    "User",
    "UserLocation",
    "ConnectedAccount",
    "Profile",
    "DEFAULT_COUNTRY_CODE",
    "DEFAULT_LOCALE",
    "FamilyMember",
    "RELATIONSHIP_CHILD",
    "RELATIONSHIP_PARTNER",
    "RELATIONSHIP_OTHER",
    "ErasureAudit",
    "EVENT_ACCOUNT_ERASED",
    "ChatAttachment",
    "ATTACHMENT_QUEUED",
    "ATTACHMENT_PROCESSING",
    "ATTACHMENT_DONE",
    "ATTACHMENT_FAILED",
    "Conversation",
    "ChatMessage",
    "IosSyncedEvent",
    "ConversationSummary",
    "ConversationEmbedding",
    "UserMemory",
    "SOURCE_EXTRACTED",
    "SOURCE_MANUAL",
    "STATUS_ACTIVE",
    "STATUS_SUPERSEDED",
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
    "OrchestrationRun",
    "RUN_PLANNING",
    "ORCH_RUN_RUNNING",
    "RUN_AWAITING_CONFIRMATION",
    "RUN_DONE",
    "TASK_PENDING",
    "TASK_AWAITING_CONFIRMATION",
    "TASK_RUNNING",
    "TASK_DONE",
    "TASK_FAILED",
    "TASK_SKIPPED",
    "TokenLock",
]
