"""The critical regression guard for Phase 2's integration mandate: the
Context Manager (long-term memory + cross-conversation retrieval) must plug
in ONLY at the free-form conversational "offtopic" fallback — NEVER at
deterministic tool-routing. A tool-routing turn's prompt/behavior must be
byte-for-byte unchanged whether or not memory/retrieval is configured.
"""
from __future__ import annotations

from app.automation import collect_service


def test_tool_routing_turn_never_calls_chat_reply(app, make_user, monkeypatch):
    """A clear automation command must route deterministically even with
    Gemini/memory fully enabled — chat_reply (the context-aware path) must
    never even be consulted for a matched tool."""
    user = make_user()
    monkeypatch.setattr(collect_service.chat_reply, "is_enabled", lambda cfg: True)
    monkeypatch.setattr(
        collect_service.chat_reply, "reply",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("chat_reply must not run for a matched tool")),
    )
    result = collect_service.collect(
        user, app.config, "add an event called Sync tomorrow at 4pm for 1 hour", state={},
    )
    assert result["matched"] is True
    assert result["tool"] == "calendar_create_event"


def test_tool_routing_prompt_args_unchanged_by_memory_config(app, make_user, monkeypatch):
    """extract_fields/route's call args for a tool-routing turn must be
    identical whether MEMORY_RETRIEVAL_ENABLED is on or off — no
    context-manager fields ever leak into that prompt."""
    user = make_user()
    captured_calls = []

    original_extract = collect_service.llm_extractor.extract_fields

    def spy_extract_fields(*args, **kwargs):
        captured_calls.append((args, kwargs))
        return original_extract(*args, **kwargs)

    monkeypatch.setattr(collect_service.llm_extractor, "extract_fields", spy_extract_fields)

    message = "add an event called Sync tomorrow at 4pm for 1 hour"
    memory_off_cfg = dict(app.config)
    memory_off_cfg["MEMORY_RETRIEVAL_ENABLED"] = False
    collect_service.collect(user, memory_off_cfg, message, state={})
    calls_off = list(captured_calls)
    captured_calls.clear()

    memory_on_cfg = dict(app.config)
    memory_on_cfg["MEMORY_RETRIEVAL_ENABLED"] = True
    collect_service.collect(user, memory_on_cfg, message, state={})
    calls_on = list(captured_calls)

    # args[0] is `config` itself, which the test deliberately varies
    # (MEMORY_RETRIEVAL_ENABLED) — everything ELSE extract_fields is called
    # with (the actual prompt-shaping arguments) must be identical. `now` is
    # excluded from the strict check: it's a live wall-clock timestamp (see
    # collect_service._now), so the two separate collect() calls resolve it a
    # few microseconds apart — a real difference, not a memory-config leak.
    # Same wall-clock second and timezone is enough to prove that.
    assert len(calls_off) == len(calls_on)
    for (args_off, kwargs_off), (args_on, kwargs_on) in zip(calls_off, calls_on):
        assert args_off[1:] == args_on[1:]
        now_off = kwargs_off.pop("now", None)
        now_on = kwargs_on.pop("now", None)
        assert kwargs_off == kwargs_on
        assert now_off.tzinfo == now_on.tzinfo
        assert now_off.replace(microsecond=0) == now_on.replace(microsecond=0) or \
            abs((now_on - now_off).total_seconds()) < 2


def test_offtopic_message_tries_context_aware_reply_before_static_refusal(app, make_user, monkeypatch):
    user = make_user()
    monkeypatch.setattr(collect_service.chat_reply, "is_enabled", lambda cfg: True)
    monkeypatch.setattr(
        collect_service.chat_reply, "reply",
        lambda cfg, u, cid, msg: ("We discussed OAuth yesterday — here's a recap.",
                                   {"retrieved_context": [{"conversation_id": "c1", "title": "Outlook", "score": 0.9}],
                                    "memory_used": []}),
    )
    result = collect_service.collect(user, app.config, "what did we discuss about OAuth?", state={})
    assert result["matched"] is False
    assert result["reply"] == "context_reply"
    assert "OAuth" in result["message"]
    assert result["retrieved_context"][0]["conversation_id"] == "c1"


def test_offtopic_falls_back_to_static_refusal_when_context_reply_fails(app, make_user, monkeypatch):
    user = make_user()
    monkeypatch.setattr(collect_service.chat_reply, "is_enabled", lambda cfg: True)
    monkeypatch.setattr(collect_service.chat_reply, "reply", lambda *a, **k: (None, {}))
    result = collect_service.collect(user, app.config, "what is the capital of France?", state={})
    assert result["matched"] is False
    assert result["reply"] == "offtopic"
    assert "can't help" in result["message"].lower()


def test_offtopic_falls_back_to_static_refusal_when_chat_reply_disabled(app, make_user, monkeypatch):
    user = make_user()
    monkeypatch.setattr(collect_service.chat_reply, "is_enabled", lambda cfg: False)
    result = collect_service.collect(user, app.config, "what is the capital of France?", state={})
    assert result["reply"] == "offtopic"
