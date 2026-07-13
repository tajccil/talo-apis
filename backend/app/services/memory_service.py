"""CRUD + prompt-loading for a user's long-term memory (:class:`UserMemory`),
plus applying an extraction proposal from
:mod:`app.automation.memory_extractor`.
"""
from __future__ import annotations

from mongoengine.errors import ValidationError

from app.models.types import utcnow
from app.models.user_memory import SOURCE_MANUAL, STATUS_ACTIVE, STATUS_SUPERSEDED, UserMemory


def list_memories(user, category: str | None = None) -> list[UserMemory]:
    query = UserMemory.objects(user_id=str(user.id), status=STATUS_ACTIVE)
    if category:
        query = query.filter(category=category)
    return list(query.order_by("-updated_at"))


def get_memory(user, memory_id: str) -> UserMemory | None:
    try:
        return UserMemory.objects(id=memory_id, user_id=str(user.id)).first()
    except ValidationError:
        return None


def create_memory(user, category: str, content: str, confidence_score: float = 1.0,
                   source: str = SOURCE_MANUAL) -> UserMemory:
    memory = UserMemory(
        user_id=str(user.id), category=category, content=content,
        confidence_score=confidence_score, source=source,
    )
    memory.save()
    return memory


def update_memory(user, memory_id: str, **fields) -> UserMemory | None:
    memory = get_memory(user, memory_id)
    if memory is None:
        return None
    for key in ("category", "content", "confidence_score"):
        if key in fields and fields[key] is not None:
            setattr(memory, key, fields[key])
    memory.updated_at = utcnow()
    memory.save()
    return memory


def delete_memory(user, memory_id: str) -> bool:
    memory = get_memory(user, memory_id)
    if memory is None:
        return False
    memory.delete()
    return True


def memories_for_prompt(user, limit: int = 20) -> list[UserMemory]:
    """Active memories only, highest-confidence/most-recent first, capped —
    what the Context Manager actually loads (never the raw CRUD list)."""
    return list(
        UserMemory.objects(user_id=str(user.id), status=STATUS_ACTIVE)
        .order_by("-confidence_score", "-updated_at")
        .limit(limit)
    )


def apply_extraction(user, candidates: list[dict], min_confidence: float = 0.5) -> list[UserMemory]:
    """Apply a list of extractor-proposed candidates:
    ``{category, content, confidence_score, action: "new"|"update"|"none",
    supersedes_id?}``. A manual (user-entered) memory is never silently
    superseded by an inference — enforced here, not left to the model's
    judgement. Returns the newly created rows."""
    created: list[UserMemory] = []
    for candidate in candidates or []:
        action = (candidate.get("action") or "none").strip().lower()
        if action == "none":
            continue
        confidence = float(candidate.get("confidence_score") or 0.0)
        if confidence < min_confidence:
            continue
        category = (candidate.get("category") or "").strip()
        content = (candidate.get("content") or "").strip()
        if not category or not content:
            continue

        # A manual (user-entered) memory is never silently superseded by an
        # inference — the extractor may still propose a NEW memory alongside
        # it, just not overwrite the user's own explicit setting.
        old = None
        if action == "update" and candidate.get("supersedes_id"):
            candidate_old = get_memory(user, str(candidate["supersedes_id"]))
            if candidate_old is not None and candidate_old.source != SOURCE_MANUAL:
                old = candidate_old

        new_memory = UserMemory(
            user_id=str(user.id), category=category, content=content,
            confidence_score=confidence, source="extracted",
        )
        new_memory.save()

        if old is not None:
            old.status = STATUS_SUPERSEDED
            old.superseded_by = str(new_memory.id)
            old.save()

        created.append(new_memory)
    return created
