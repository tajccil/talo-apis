"""Model package. Import all documents so MongoEngine registers them."""
from __future__ import annotations

from app.models.async_job import (
    JOB_CANCELLED,
    JOB_COMPLETED,
    JOB_FAILED,
    JOB_KIND_CHAT,
    JOB_KIND_COLLECT,
    JOB_KIND_ORCHESTRATE,
    JOB_QUEUED,
    JOB_RUNNING,
    AsyncJob,
)
from app.models.activity_log import ActivityLog
from app.models.brief_cache import CACHE_TRAVEL, CACHE_WEATHER, BriefCache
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
from app.models.event_travel import EventTravel
from app.models.ios_synced_event import IosSyncedEvent
from app.models.knowledge_item import (
    ITEM_CONTACT,
    ITEM_EMAIL,
    ITEM_EVENT,
    ITEM_NOTE,
    ITEM_TASK,
    KnowledgeItem,
)
from app.models.suggestion import (
    ACTIVE_STATUSES,
    ALL_STATUSES,
    STATUS_ACCEPTED,
    STATUS_COMPLETED,
    STATUS_DISMISSED,
    STATUS_DISPLAYED,
    STATUS_EXPIRED,
    STATUS_GENERATED,
    STATUS_SNOOZED,
    STATUS_VIEWED,
    InvalidTransition,
    Suggestion,
)
from app.models.sync_state import (
    CURSOR_DELTA,
    CURSOR_NEXT,
    CURSOR_TIMESTAMP,
    PHASE_BACKFILL,
    PHASE_DELTA,
    STATUS_BACKFILLING,
    STATUS_SYNCING,
    STATUS_THROTTLED,
    SyncState,
)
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
from app.models.device_token import (
    ALLOWED_PLATFORMS,
    PLATFORM_ANDROID,
    PLATFORM_IOS,
    DeviceToken,
)
from app.models.push_notification_log import (
    NOTIFICATION_BRIEF_READY,
    NOTIFICATION_GIFT,
    NOTIFICATION_TRAVEL,
    PushNotificationLog,
)
from app.models.subscription import Subscription
from app.models.webhook_event import WebhookEvent
from app.models.erasure_audit import EVENT_ACCOUNT_ERASED, ErasureAudit
from app.models.family_member import (
    RELATIONSHIP_CHILD,
    RELATIONSHIP_OTHER,
    RELATIONSHIP_PARTNER,
    FamilyMember,
)
from app.models.profile import DEFAULT_COUNTRY_CODE, DEFAULT_LOCALE, Profile
from app.models.person import (
    ORIGIN_CALENDAR,
    ORIGIN_CONTACT,
    ORIGIN_EMAIL,
    ORIGIN_MENTION,
    STATUS_MERGED,
    Person,
)
from app.models.project import Project
from app.models.organisation import Organisation
from app.models.entity_link import EntityLink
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
    "KnowledgeItem",
    "ITEM_EMAIL",
    "ITEM_EVENT",
    "ITEM_CONTACT",
    "ITEM_TASK",
    "ITEM_NOTE",
    "SyncState",
    "Person",
    "ORIGIN_CONTACT",
    "ORIGIN_EMAIL",
    "ORIGIN_CALENDAR",
    "ORIGIN_MENTION",
    "STATUS_MERGED",
    "Project",
    "Organisation",
    "EntityLink",
    "STATUS_BACKFILLING",
    "STATUS_SYNCING",
    "STATUS_THROTTLED",
    "PHASE_BACKFILL",
    "PHASE_DELTA",
    "CURSOR_DELTA",
    "CURSOR_NEXT",
    "CURSOR_TIMESTAMP",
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
    "BriefCache",
    "CACHE_WEATHER",
    "CACHE_TRAVEL",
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
    "AsyncJob",
    "JOB_KIND_COLLECT",
    "JOB_KIND_CHAT",
    "JOB_KIND_ORCHESTRATE",
    "JOB_QUEUED",
    "JOB_RUNNING",
    "JOB_COMPLETED",
    "JOB_FAILED",
    "JOB_CANCELLED",
    "ActivityLog",
    "DeviceToken",
    "PLATFORM_IOS",
    "PLATFORM_ANDROID",
    "ALLOWED_PLATFORMS",
    "PushNotificationLog",
    "NOTIFICATION_BRIEF_READY",
    "NOTIFICATION_TRAVEL",
    "NOTIFICATION_GIFT",
    "Subscription",
    "WebhookEvent",
    "Suggestion",
    "InvalidTransition",
    "ALL_STATUSES",
    "ACTIVE_STATUSES",
    "STATUS_GENERATED",
    "STATUS_DISPLAYED",
    "STATUS_VIEWED",
    "STATUS_ACCEPTED",
    "STATUS_DISMISSED",
    "STATUS_SNOOZED",
    "STATUS_COMPLETED",
    "STATUS_EXPIRED",
]
