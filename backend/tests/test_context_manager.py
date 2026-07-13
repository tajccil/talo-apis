"""context_manager.build_context: sourcing the four context blocks, and
graceful degradation when Qdrant/Gemini embedding is unavailable."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.models.chat_message import ROLE_ASSISTANT, ROLE_USER, ChatMessage
from app.models.conversation import Conversation
from app.models.conversation_summary import ConversationSummary
from app.services import context_manager, memory_service, vector_search_service


class _Resp:
    def __init__(self, status, payload=None):
        self.status_code = status
        self._payload = payload or {}

    def json(self):
        return self._payload


def test_build_context_loads_recent_messages_and_memories(app, make_user):
    user = make_user()
    convo = Conversation(user_id=str(user.id)).save()
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    ChatMessage(conversation_id=str(convo.id), user_id=str(user.id), role=ROLE_USER, text="hi",
                created_at=base).save()
    ChatMessage(conversation_id=str(convo.id), user_id=str(user.id), role=ROLE_ASSISTANT, text="hello!",
                created_at=base + timedelta(minutes=1)).save()
    memory_service.create_memory(user, "tone", "casual")

    bundle = context_manager.build_context({"MEMORY_RETRIEVAL_ENABLED": False, "GEMINI_API_KEY": ""},
                                            user, str(convo.id), "what's up?")
    assert [m["text"] for m in bundle["recent_messages"]] == ["hi", "hello!"]
    assert bundle["user_memories"][0]["content"] == "casual"
    assert bundle["retrieved_conversations"] == []  # embeddings disabled


def test_build_context_includes_current_conversation_summary(app, make_user):
    user = make_user()
    convo = Conversation(user_id=str(user.id)).save()
    ConversationSummary(conversation_id=str(convo.id), user_id=str(user.id), summary="prior summary text").save()

    bundle = context_manager.build_context({"MEMORY_RETRIEVAL_ENABLED": False, "GEMINI_API_KEY": ""},
                                            user, str(convo.id), "continue")
    assert bundle["conversation_summary"]["summary"] == "prior summary text"


def test_build_context_retrieves_relevant_past_conversations(app, make_user, monkeypatch):
    user = make_user()
    other_convo_id = "000000000000000000000001"
    ConversationSummary(conversation_id=other_convo_id, user_id=str(user.id), summary="Outlook OAuth details").save()
    vector_search_service.vector_search_service.upsert(
        str(user.id), other_convo_id, [0.5] * 768, {"title": "Outlook integration", "created_at": 0},
    )

    config = {"MEMORY_RETRIEVAL_ENABLED": True, "GEMINI_API_KEY": "k", "EMBEDDING_MODEL": "text-embedding-004",
              "MEMORY_RETRIEVAL_TOP_K": 5}
    monkeypatch.setattr(
        "app.services.embedding_service.requests.post",
        lambda *a, **k: _Resp(200, {"embedding": {"values": [0.5] * 768}}),
    )

    bundle = context_manager.build_context(config, user, None, "how do I refresh the token?")
    assert len(bundle["retrieved_conversations"]) == 1
    assert bundle["retrieved_conversations"][0]["conversation_id"] == other_convo_id
    assert bundle["retrieved_conversations"][0]["summary_text"] == "Outlook OAuth details"


def test_build_context_gracefully_degrades_when_qdrant_down(app, make_user, monkeypatch):
    from app.extensions import vector_store

    user = make_user()
    monkeypatch.setattr(vector_store, "client", lambda: None)
    config = {"MEMORY_RETRIEVAL_ENABLED": True, "GEMINI_API_KEY": "k"}
    monkeypatch.setattr(
        "app.services.embedding_service.requests.post",
        lambda *a, **k: _Resp(200, {"embedding": {"values": [0.1] * 768}}),
    )

    # Must still return a usable (memory-only) bundle, never raise.
    bundle = context_manager.build_context(config, user, None, "anything")
    assert bundle["retrieved_conversations"] == []


def test_build_prompt_returns_body_and_retrieval_debug(app, make_user):
    user = make_user()
    config = {"MEMORY_RETRIEVAL_ENABLED": False, "GEMINI_API_KEY": ""}
    body, debug = context_manager.build_prompt(config, user, None, "hello")
    assert "systemInstruction" in body
    assert debug["retrieved_context"] == []
    assert debug["memory_used"] == []
