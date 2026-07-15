"""prompt_builder: pure unit tests — token estimation, recency-decay ranking,
and the priority-drop trimming order (no I/O, fixture strings only)."""
from __future__ import annotations

from app.services import prompt_builder

_DAY = 86400


def test_estimate_tokens_scales_with_length():
    assert prompt_builder.estimate_tokens("") == 0
    short = prompt_builder.estimate_tokens("hello")
    long = prompt_builder.estimate_tokens("hello " * 100)
    assert 0 < short < long


def test_rank_prefers_recent_over_older_similar_score():
    now = 1_000_000.0
    items = [
        {"conversation_id": "old", "score": 0.85, "created_at": now - 180 * _DAY},
        {"conversation_id": "yesterday", "score": 0.80, "created_at": now - 1 * _DAY},
    ]
    ranked = prompt_builder.rank(items, now_epoch=now)
    assert [r["conversation_id"] for r in ranked] == ["yesterday", "old"]


def test_rank_pure_score_wins_when_recency_is_equal():
    now = 1_000_000.0
    items = [
        {"conversation_id": "lower", "score": 0.5, "created_at": now},
        {"conversation_id": "higher", "score": 0.9, "created_at": now},
    ]
    ranked = prompt_builder.rank(items, now_epoch=now)
    assert [r["conversation_id"] for r in ranked] == ["higher", "lower"]


def _bundle(**overrides):
    base = {
        "system_prompt": "SYSTEM",
        "current_user_message": "current question",
        "recent_messages": [{"role": "user", "text": "earlier msg 1"}, {"role": "assistant", "text": "reply 1"}],
        "user_memories": [{"category": "tone", "content": "casual", "memory_id": "m1"}],
        "retrieved_conversations": [{"conversation_id": "c1", "title": "Outlook setup", "summary_text": "discussed OAuth"}],
        "conversation_summary": {"summary": "long summary text"},
    }
    base.update(overrides)
    return base


def test_build_final_prompt_uses_talo_persona_when_no_system_prompt_given():
    # When the bundle supplies no system_prompt (the live path — context_manager
    # passes None so prompt_builder owns the default), the TALO orchestrator
    # persona is what reaches Gemini.
    body = prompt_builder.build_final_prompt(_bundle(system_prompt=None), token_budget=10_000)
    system_text = body["systemInstruction"]["parts"][0]["text"]
    assert "TALO Automation Orchestrator" in system_text
    assert "Does that sound good?" in system_text


def test_build_final_prompt_never_drops_system_prompt_or_current_message():
    body = prompt_builder.build_final_prompt(_bundle(), token_budget=1)  # absurdly tight budget
    assert "SYSTEM" in body["systemInstruction"]["parts"][0]["text"]
    assert body["contents"][-1]["parts"][0]["text"] == "current question"


def test_build_final_prompt_drops_lowest_priority_first_when_tight():
    # Budget fits system+current message plus a little, but not everything —
    # the LAST priority items (older messages beyond recent, then summary,
    # then retrieved chats, then memory) should be the first casualties.
    tiny_budget = prompt_builder.estimate_tokens("SYSTEM") + prompt_builder.estimate_tokens("current question") + 5
    body = prompt_builder.build_final_prompt(_bundle(), token_budget=tiny_budget)
    system_text = body["systemInstruction"]["parts"][0]["text"]
    # With almost no budget left, memory/retrieved/summary blocks should be gone.
    assert "long summary text" not in system_text
    assert "Outlook setup" not in system_text


def test_build_final_prompt_keeps_everything_with_generous_budget():
    body = prompt_builder.build_final_prompt(_bundle(), token_budget=10_000)
    system_text = body["systemInstruction"]["parts"][0]["text"]
    assert "casual" in system_text
    assert "Outlook setup" in system_text
    assert "long summary text" in system_text
    assert len(body["contents"]) == 3  # 2 recent + current message


def test_build_final_prompt_contents_role_mapping():
    body = prompt_builder.build_final_prompt(_bundle(), token_budget=10_000)
    roles = [c["role"] for c in body["contents"]]
    assert roles == ["user", "model", "user"]
