"""Account/household data erasure (US-E2-API-3, GDPR / CAT 12).

A genuine erasure request — distinct from the soft-delete used for ordinary
family-member removal. It HARD-deletes every piece of user-generated data (no
soft-retention of children's records beyond the non-personal audit trail),
removes any files stored on disk, purges Qdrant vectors, writes one
non-personal audit record, and invalidates all of the user's active sessions
by bumping their session epoch.

The set of collections erased is data-driven (see ``_erasure_collections``):
each entry is a ``(Model, owner-field)`` pair, so a new user-owned collection
joins the cascade by adding one line — no change to the loop or the route.
Collections are grouped and ordered so a dependent is always erased before
whatever it references (e.g. a conversation's messages/summary/embedding
before the conversation itself) — belt-and-braces given Mongo enforces no
foreign keys of its own, so nothing is ever left pointing at an
already-deleted parent if a later step fails. ``ChatAttachment`` additionally
removes the file it points at on disk, not just the Mongo row.

The always-present collections are imported directly; other collections
(including ``Suggestion`` from US-E4-API-1 and ``ActivityLog`` from US-E5-API-1,
both now implemented and erased) are resolved through a generic optional path
that skips any model not importable in this deployment — so the endpoint keeps
working unchanged as future collections are added or removed.

The ``User``/``ConnectedAccount`` records (and the OAuth tokens on the latter)
are deliberately NOT erased here (out of scope per the issue; a documented
follow-up, and the account-disconnect flow's job, not this one's). The only
write made to the ``User`` document is the ``session_epoch`` bump used to
invalidate sessions — that is the invalidation mechanism, not erasure of
identity/PII.

This Mongo deployment runs standalone (no replica set — see docker-compose.yml),
so multi-document ACID transactions aren't available here. Each collection is
therefore erased independently and best-effort: a failure deleting one
collection is logged and does not abort the rest, so a transient issue with
one collection can never leave MORE data behind than necessary. Every log line
below is restricted to collection names, row counts, and the SALTED HASH of
the user id — never the raw user id, email, password, tokens, or any stored
content.
"""
from __future__ import annotations

import hashlib
import importlib
import logging
import os

from flask import current_app

from app.models.chat_attachment import ChatAttachment
from app.models.chat_message import ChatMessage
from app.models.conversation import Conversation
from app.models.conversation_embedding import ConversationEmbedding
from app.models.conversation_summary import ConversationSummary
from app.models.entity_link import EntityLink
from app.models.erasure_audit import EVENT_ACCOUNT_ERASED, ErasureAudit
from app.models.family_member import FamilyMember
from app.models.knowledge_item import KnowledgeItem
from app.models.organisation import Organisation
from app.models.person import Person
from app.models.profile import Profile
from app.models.project import Project
from app.models.sync_state import SyncState
from app.models.types import utcnow
from app.models.user_location import UserLocation
from app.models.user_memory import UserMemory
from app.services.vector_search_service import vector_search_service

log = logging.getLogger(__name__)

# Chat history: a conversation's dependents erased before the conversation
# itself. ChatAttachment is handled separately (see `_delete_attachments`) so
# its stored file is removed alongside the Mongo row.
_CHAT_COLLECTIONS: list[tuple[type, str]] = [
    (ConversationEmbedding, "user_id"),
    (ChatMessage, "user_id"),
    (ConversationSummary, "user_id"),
    (Conversation, "user_id"),
]

# Long-term personal data outside the chat transcript itself.
_PERSONAL_DATA_COLLECTIONS: list[tuple[type, str]] = [
    (UserMemory, "user_id"),
    (UserLocation, "user_id"),
]

# Automation/operational records discovered by auditing every model with a
# user-ownership field (see US-E2-API-3 follow-up) — each one carries genuine
# user-generated content (a message, a workflow's goal, a synced event's
# title/time/location, an action summary), unlike `ConnectedAccount`, which is
# credential/connection bookkeeping and is deliberately preserved.
_AUTOMATION_COLLECTIONS: list[tuple[type, str]] = []


def _optional_model(module_path: str, class_name: str) -> type | None:
    try:
        return getattr(importlib.import_module(module_path), class_name)
    except (ImportError, AttributeError):
        return None


def _load_automation_collections() -> list[tuple[type, str]]:
    """Resolve the automation/operational cascade once, at import time.

    Imported lazily via ``_optional_model`` (rather than a plain top-level
    ``from ... import ...``) purely so one missing/renamed model in this
    group can never break the whole module import — each is independently
    optional in the same spirit as ``_OPTIONAL_COLLECTIONS`` below, even
    though all of them exist in this codebase today.
    """
    specs = [
        ("app.models.orchestration_run", "OrchestrationRun", "user_id"),
        ("app.models.async_job", "AsyncJob", "user_id"),
        ("app.models.automation_workflow", "AutomationWorkflow", "user_id"),
        ("app.models.ios_synced_event", "IosSyncedEvent", "user_id"),
        ("app.models.audit_log", "AuditLog", "user_id"),
        ("app.models.brief_cache", "BriefCache", "user_id"),
    ]
    out = []
    for module_path, class_name, field in specs:
        model = _optional_model(module_path, class_name)
        if model is not None:
            out.append((model, field))
    return out


_AUTOMATION_COLLECTIONS = _load_automation_collections()

# Knowledge graph + household -- (Model, owner-field) for collections that
# always exist.
_CORE_COLLECTIONS: list[tuple[type, str]] = [
    # Knowledge base + incremental-sync state (AI Executive Assistant memory).
    (KnowledgeItem, "user_id"),
    (SyncState, "user_id"),
    # Cross-application knowledge graph (persons/projects/orgs + edges).
    (Person, "user_id"),
    (Project, "user_id"),
    (Organisation, "user_id"),
    (EntityLink, "user_id"),
    (Profile, "user_id"),
    (FamilyMember, "user_id"),
]

# (module, class-name, owner-field) for collections owned by future stories.
# Resolved at call time; absent models are skipped without failing the endpoint.
_OPTIONAL_COLLECTIONS: list[tuple[str, str, str]] = [
    ("app.models.suggestion", "Suggestion", "user_id"),
    ("app.models.activity_log", "ActivityLog", "user_id"),
    # Push device registry + send ledger (US-E7-API-1). Device tokens are device
    # PII and the send log is user activity, so both are purged on erasure.
    ("app.models.device_token", "DeviceToken", "user_id"),
    ("app.models.push_notification_log", "PushNotificationLog", "user_id"),
    # Billing subscription (US-E7-API-2). Holds the Stripe customer/subscription
    # reference (PII); purged on erasure. WebhookEvent is a global idempotency
    # ledger (not user-owned) and is deliberately NOT included.
    ("app.models.subscription", "Subscription", "user_id"),
]


def _erasure_collections() -> list[tuple[type, str]]:
    """Resolve the full ``[(Model, owner-field)]`` cascade for this deployment.

    Core collections are always included. Optional collections are added only if
    their model is importable — a not-yet-implemented model is skipped silently
    so the erasure endpoint keeps working as future stories land.
    """
    collections = list(_CORE_COLLECTIONS)
    for module_path, class_name, field in _OPTIONAL_COLLECTIONS:
        model = _optional_model(module_path, class_name)
        if model is not None:
            collections.append((model, field))
    return collections


def _hash_user_id(user_id: str) -> str:
    """Salted, one-way hash of the user id (non-reversible, non-PII).

    Salted with the app secret so the stored value can't be reproduced by
    hashing a guessed/known user id without also knowing the deployment secret.
    """
    salt = str(current_app.config.get("APP_JWT_SECRET", ""))
    return hashlib.sha256(f"{salt}:{user_id}".encode("utf-8")).hexdigest()


def _delete_owned(model: type, field: str, user_id: str) -> int:
    """Count then hard-delete every ``model`` row owned by ``user_id``.

    No soft-delete: this is genuine erasure, not the app's ordinary
    soft-delete convention (see ``FamilyMember``). Idempotent by construction
    — deleting an already-empty queryset is a safe no-op that counts zero.
    """
    queryset = model.objects(**{field: user_id})
    count = queryset.count()
    queryset.delete()
    return count


def _delete_attachments(user_id: str) -> int:
    """Hard-delete every ``ChatAttachment`` row for this user, best-effort
    removing each one's stored file first (mirrors the same file-then-row
    order already used by ``chat.py``'s ``delete_attachment``/
    ``delete_conversation``). An already-missing file is not an error."""
    attachments = ChatAttachment.objects(user_id=user_id)
    count = attachments.count()
    for att in attachments:
        if att.file_path:
            try:
                os.remove(att.file_path)
            except OSError:
                pass
    attachments.delete()
    return count


def _safe_delete(deleted_counts: dict, model: type, field: str, user_id: str) -> None:
    """Delete one owned collection, recording its row count.

    Best-effort: logs and continues on failure rather than aborting the whole
    erasure. This Mongo deployment has no replica set, so real multi-document
    transactions aren't available (see module docstring) — continuing past a
    single failing collection is the closest available approximation of
    "partial failure must not leave more data behind than necessary".
    """
    collection = model._meta["collection"]
    try:
        deleted_counts[collection] = _delete_owned(model, field, user_id)
    except Exception:  # noqa: BLE001 -- one failing collection must not abort the rest
        log.warning("erasure: failed to delete %s, continuing", collection, exc_info=True)


def erase_user_data(user) -> dict:
    """Hard-delete every user-generated record for this user, audit it,
    invalidate sessions.

    Returns a summary ``{"deleted_counts": {...}}``. Idempotent: a second call
    finds every collection already empty and simply records zero counts.
    """
    user_id = str(user.id)
    hashed_id = _hash_user_id(user_id)
    deleted_counts: dict[str, int] = {}

    log.info("erasure: starting profile erasure user_hash=%s", hashed_id)

    log.info("erasure: deleting chat history user_hash=%s", hashed_id)
    for model, field in _CHAT_COLLECTIONS:
        _safe_delete(deleted_counts, model, field, user_id)

    log.info("erasure: deleting uploaded attachments user_hash=%s", hashed_id)
    try:
        deleted_counts[ChatAttachment._meta["collection"]] = _delete_attachments(user_id)
    except Exception:  # noqa: BLE001 -- see _safe_delete
        log.warning("erasure: failed to delete chat_attachments, continuing", exc_info=True)

    log.info("erasure: deleting memories and location user_hash=%s", hashed_id)
    for model, field in _PERSONAL_DATA_COLLECTIONS:
        _safe_delete(deleted_counts, model, field, user_id)

    log.info("erasure: deleting automation records user_hash=%s", hashed_id)
    for model, field in _AUTOMATION_COLLECTIONS:
        _safe_delete(deleted_counts, model, field, user_id)

    log.info("erasure: deleting profile and knowledge graph user_hash=%s", hashed_id)
    for model, field in _erasure_collections():
        _safe_delete(deleted_counts, model, field, user_id)

    # Purge the user's vector embeddings (knowledge + conversation points) from
    # Qdrant too — the Mongo deletes above only remove the bookkeeping rows.
    # Best-effort: vector_search_service swallows failures, so a Qdrant outage
    # never blocks erasure of the primary (Mongo) records.
    log.info("erasure: deleting vectors user_hash=%s", hashed_id)
    try:
        vector_search_service.delete_user(user_id)
    except Exception:  # noqa: BLE001 -- see _safe_delete
        log.warning("erasure: vector deletion failed, continuing", exc_info=True)

    log.info("erasure: writing audit record user_hash=%s", hashed_id)
    ErasureAudit(
        event=EVENT_ACCOUNT_ERASED,
        hashed_user_id=hashed_id,
        deleted_counts=deleted_counts,
        erased_at=utcnow(),
    ).save()

    # Invalidate every active session: bump the epoch the session JWT is checked
    # against (see app.auth.session). The user's existing tokens now 401.
    user.session_epoch = int(user.session_epoch or 0) + 1
    user.save()

    log.info("erasure: profile erasure complete user_hash=%s", hashed_id)
    return {"deleted_counts": deleted_counts}
