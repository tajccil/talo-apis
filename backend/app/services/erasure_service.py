"""Account/household data erasure (US-E2-API-3, GDPR / CAT 12).

A genuine erasure request — distinct from the soft-delete used for ordinary
family-member removal. It HARD-deletes every household row for the user (no
soft-retention of children's records beyond the non-personal audit trail),
writes one non-personal audit record, and invalidates all of the user's active
sessions by bumping their session epoch.

Scope is intentionally limited to the collections the acceptance criteria name.
Additional user-owned collections (``Suggestion`` from US-E4-API-1,
``ActivityLog`` from US-E5-API-1) join the cascade by appending to
``_ERASURE_COLLECTIONS`` once those models exist — the loop below picks them up
without any other change. The ``User``/``ConnectedAccount`` records are
deliberately NOT erased here (a documented follow-up decision).
"""
from __future__ import annotations

import hashlib

from flask import current_app

from app.models.erasure_audit import EVENT_ACCOUNT_ERASED, ErasureAudit
from app.models.family_member import FamilyMember
from app.models.profile import Profile
from app.models.types import utcnow

# (Model, owner-field). Extend as new user-owned, AC-named collections land.
_ERASURE_COLLECTIONS: list[tuple[type, str]] = [
    (Profile, "user_id"),
    (FamilyMember, "user_id"),
]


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

    for model, field in _ERASURE_COLLECTIONS:
        queryset = model.objects(**{field: user_id})
        collection = model._meta["collection"]
        # Count first, then hard-delete (no deleted_at soft-delete here).
        deleted_counts[collection] = queryset.count()
        queryset.delete()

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
