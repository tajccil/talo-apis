"""Account/household data erasure (US-E2-API-3, GDPR / CAT 12).

A genuine erasure request — distinct from the soft-delete used for ordinary
family-member removal. It HARD-deletes every household row for the user (no
soft-retention of children's records beyond the non-personal audit trail),
writes one non-personal audit record, and invalidates all of the user's active
sessions by bumping their session epoch.

The set of collections erased is data-driven (see ``_erasure_collections``):
each entry is a ``(Model, owner-field)`` pair, so a new user-owned collection
joins the cascade by adding one line — no change to the loop or the route. The
always-present collections (``Profile``, ``FamilyMember``) are imported
directly; collections that belong to not-yet-implemented stories
(``Suggestion`` from US-E4-API-1, ``ActivityLog`` from US-E5-API-1) are resolved
optionally and skipped gracefully when their model does not exist yet — the
endpoint never fails because a future collection is absent.

The ``User``/``ConnectedAccount`` records are deliberately NOT erased here (out
of scope per the issue; a documented follow-up). The only write made to the
``User`` document is the ``session_epoch`` bump used to invalidate sessions —
that is the invalidation mechanism, not erasure of identity/PII.
"""
from __future__ import annotations

import hashlib
import importlib

from flask import current_app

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
from app.services.vector_search_service import vector_search_service

# (Model, owner-field) for collections that always exist.
_CORE_COLLECTIONS: list[tuple[type, str]] = [
    (Profile, "user_id"),
    (FamilyMember, "user_id"),
    # Knowledge base + incremental-sync state (AI Executive Assistant memory).
    (KnowledgeItem, "user_id"),
    (SyncState, "user_id"),
    # Cross-application knowledge graph (persons/projects/orgs + edges).
    (Person, "user_id"),
    (Project, "user_id"),
    (Organisation, "user_id"),
    (EntityLink, "user_id"),
]

# (module, class-name, owner-field) for collections owned by future stories.
# Resolved at call time; absent models are skipped without failing the endpoint.
_OPTIONAL_COLLECTIONS: list[tuple[str, str, str]] = [
    ("app.models.suggestion", "Suggestion", "user_id"),
    ("app.models.activity_log", "ActivityLog", "user_id"),
]


def _erasure_collections() -> list[tuple[type, str]]:
    """Resolve the full ``[(Model, owner-field)]`` cascade for this deployment.

    Core collections are always included. Optional collections are added only if
    their model is importable — a not-yet-implemented model is skipped silently
    so the erasure endpoint keeps working as future stories land.
    """
    collections = list(_CORE_COLLECTIONS)
    for module_path, class_name, field in _OPTIONAL_COLLECTIONS:
        try:
            model = getattr(importlib.import_module(module_path), class_name)
        except (ImportError, AttributeError):
            continue  # Model not in this codebase yet — skip gracefully.
        collections.append((model, field))
    return collections


def _hash_user_id(user_id: str) -> str:
    """Salted, one-way hash of the user id (non-reversible, non-PII).

    Salted with the app secret so the stored value can't be reproduced by
    hashing a guessed/known user id without also knowing the deployment secret.
    """
    salt = str(current_app.config.get("APP_JWT_SECRET", ""))
    return hashlib.sha256(f"{salt}:{user_id}".encode("utf-8")).hexdigest()


def erase_user_data(user) -> dict:
    """Hard-delete the user's household data, audit it, invalidate sessions.

    Returns a summary ``{"deleted_counts": {...}}``. Idempotent: a second call
    simply deletes nothing and records zero counts.
    """
    user_id = str(user.id)
    deleted_counts: dict[str, int] = {}

    for model, field in _erasure_collections():
        queryset = model.objects(**{field: user_id})
        collection = model._meta["collection"]
        # Count first, then hard-delete (no deleted_at soft-delete here).
        deleted_counts[collection] = queryset.count()
        queryset.delete()

    # Purge the user's vector embeddings (knowledge + conversation points) from
    # Qdrant too — the Mongo delete above only removes the bookkeeping rows.
    # Best-effort: vector_search_service swallows failures, so a Qdrant outage
    # never blocks erasure of the primary (Mongo) records.
    vector_search_service.delete_user(user_id)

    ErasureAudit(
        event=EVENT_ACCOUNT_ERASED,
        hashed_user_id=_hash_user_id(user_id),
        deleted_counts=deleted_counts,
        erased_at=utcnow(),
    ).save()

    # Invalidate every active session: bump the epoch the session JWT is checked
    # against (see app.auth.session). The user's existing tokens now 401.
    user.session_epoch = int(user.session_epoch or 0) + 1
    user.save()

    return {"deleted_counts": deleted_counts}
