"""memory_service: CRUD, prompt-loading ordering/filtering, and
apply_extraction's new/update/manual-protection logic.
"""
from __future__ import annotations

from app.models.user_memory import STATUS_ACTIVE, STATUS_SUPERSEDED, UserMemory
from app.services import memory_service


def test_create_list_update_delete(app, make_user):
    user = make_user()
    memory = memory_service.create_memory(user, "preferred_language", "TypeScript")
    assert memory.category == "preferred_language"

    memories = memory_service.list_memories(user)
    assert len(memories) == 1

    updated = memory_service.update_memory(user, str(memory.id), content="Python")
    assert updated.content == "Python"

    assert memory_service.delete_memory(user, str(memory.id)) is True
    assert memory_service.list_memories(user) == []


def test_list_memories_scoped_to_owner(app, make_user):
    user_a = make_user(email="a@example.com")
    user_b = make_user(email="b@example.com")
    memory_service.create_memory(user_a, "tone", "casual")
    memory_service.create_memory(user_b, "tone", "formal")

    assert [m.content for m in memory_service.list_memories(user_a)] == ["casual"]
    assert memory_service.get_memory(user_b, "not-an-id") is None


def test_memories_for_prompt_ordered_by_confidence_then_recency(app, make_user):
    user = make_user()
    UserMemory(user_id=str(user.id), category="a", content="low", confidence_score=0.3).save()
    UserMemory(user_id=str(user.id), category="b", content="high", confidence_score=0.9).save()
    UserMemory(user_id=str(user.id), category="c", content="superseded",
               confidence_score=0.95, status=STATUS_SUPERSEDED).save()

    prompt_memories = memory_service.memories_for_prompt(user)
    assert [m.content for m in prompt_memories] == ["high", "low"]  # superseded excluded


def test_apply_extraction_creates_new_memory(app, make_user):
    user = make_user()
    created = memory_service.apply_extraction(user, [
        {"category": "preferred_language", "content": "TypeScript", "confidence_score": 0.9, "action": "new"},
    ])
    assert len(created) == 1
    assert created[0].status == STATUS_ACTIVE


def test_apply_extraction_below_confidence_floor_is_discarded(app, make_user):
    user = make_user()
    created = memory_service.apply_extraction(user, [
        {"category": "tone", "content": "sarcastic?", "confidence_score": 0.2, "action": "new"},
    ], min_confidence=0.5)
    assert created == []
    assert memory_service.list_memories(user) == []


def test_apply_extraction_supersedes_old_extracted_memory(app, make_user):
    user = make_user()
    old = memory_service.create_memory(user, "preferred_language", "Python", source="extracted")
    created = memory_service.apply_extraction(user, [
        {"category": "preferred_language", "content": "TypeScript", "confidence_score": 0.9,
         "action": "update", "supersedes_id": str(old.id)},
    ])
    assert len(created) == 1
    old.reload()
    assert old.status == STATUS_SUPERSEDED
    assert old.superseded_by == str(created[0].id)
    # The old row is never deleted — it's an audit trail, not gone.
    assert UserMemory.objects(id=old.id).first() is not None
    # memories_for_prompt only ever sees the active, current fact.
    assert [m.content for m in memory_service.memories_for_prompt(user)] == ["TypeScript"]


def test_apply_extraction_never_supersedes_a_manual_memory(app, make_user):
    user = make_user()
    manual = memory_service.create_memory(user, "preferred_language", "Rust", source="manual")
    memory_service.apply_extraction(user, [
        {"category": "preferred_language", "content": "TypeScript", "confidence_score": 0.9,
         "action": "update", "supersedes_id": str(manual.id)},
    ])
    manual.reload()
    assert manual.status == STATUS_ACTIVE  # untouched
    # Both the user's manual fact and the new inferred one coexist.
    contents = {m.content for m in memory_service.memories_for_prompt(user)}
    assert contents == {"Rust", "TypeScript"}
