"""conversation_summary_service: regeneration thresholding, summary upsert,
and the embedding trigger (mocked Gemini + real in-memory Qdrant)."""
from __future__ import annotations

import json

from app.models.chat_message import ROLE_ASSISTANT, ROLE_USER, ChatMessage
from app.models.conversation import Conversation
from app.models.conversation_embedding import ConversationEmbedding
from app.models.conversation_summary import ConversationSummary
from app.services import conversation_summary_service


class _Resp:
    def __init__(self, status, payload=None, text=""):
        self.status_code = status
        self._payload = payload or {}
        self.text = text

    def json(self):
        return self._payload


def _gemini_text(obj):
    return {"candidates": [{"content": {"parts": [{"text": json.dumps(obj)}]}}]}


def _seed_conversation(user, n_messages=4):
    convo = Conversation(user_id=str(user.id), title="Outlook integration").save()
    for i in range(n_messages):
        ChatMessage(
            conversation_id=str(convo.id), user_id=str(user.id),
            role=ROLE_USER if i % 2 == 0 else ROLE_ASSISTANT,
            text=f"message {i} about OAuth token refresh",
        ).save()
    return convo


def test_needs_regeneration_true_when_no_summary_exists(app, make_user):
    user = make_user()
    convo = _seed_conversation(user)
    assert conversation_summary_service.needs_regeneration(str(convo.id)) is True


def test_needs_regeneration_false_for_empty_conversation(app, make_user):
    user = make_user()
    convo = Conversation(user_id=str(user.id)).save()
    assert conversation_summary_service.needs_regeneration(str(convo.id)) is False


def test_needs_regeneration_thresholding(app, make_user):
    user = make_user()
    convo = _seed_conversation(user, n_messages=4)
    ConversationSummary(
        conversation_id=str(convo.id), user_id=str(user.id),
        summary="s", message_count_at_summary=4,
    ).save()
    assert conversation_summary_service.needs_regeneration(str(convo.id), every_n_messages=8) is False

    for i in range(4, 12):
        ChatMessage(conversation_id=str(convo.id), user_id=str(user.id), role=ROLE_USER, text=f"m{i}").save()
    assert conversation_summary_service.needs_regeneration(str(convo.id), every_n_messages=8) is True


def test_generate_summary_upserts_and_embeds(app, make_user, monkeypatch):
    user = make_user()
    convo = _seed_conversation(user)

    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "k")
    monkeypatch.setitem(app.config, "MEMORY_RETRIEVAL_ENABLED", True)

    def fake_post(url, params=None, json=None, timeout=None):
        if "embedContent" in url:
            return _Resp(200, {"embedding": {"values": [0.1] * 768}})
        return _Resp(200, _gemini_text({
            "summary": "Discussed refreshing the Outlook OAuth token.",
            "key_decisions": ["Use refresh_token grant"],
            "important_facts": ["Token expires after 1 hour"],
            "topics": ["outlook", "oauth"],
            "entities": ["Outlook"],
        }))

    monkeypatch.setattr(conversation_summary_service.requests, "post", fake_post)
    monkeypatch.setattr(
        "app.services.embedding_service.requests.post", fake_post,
    )

    summary = conversation_summary_service.generate_summary(app.config, user, str(convo.id))
    assert summary is not None
    assert "Outlook OAuth" in summary.summary
    assert summary.topics == ["outlook", "oauth"]
    assert summary.message_count_at_summary == 4

    stored = ConversationSummary.objects(conversation_id=str(convo.id)).first()
    assert stored.summary == summary.summary

    embedding_row = ConversationEmbedding.objects(conversation_id=str(convo.id)).first()
    assert embedding_row is not None
    assert embedding_row.dimension == 768

    from app.services.vector_search_service import VectorSearchService
    hits = VectorSearchService().search(str(user.id), [0.1] * 768, top_k=5)
    assert any(h["conversation_id"] == str(convo.id) for h in hits)


def test_generate_summary_returns_none_on_gemini_failure(app, make_user, monkeypatch):
    user = make_user()
    convo = _seed_conversation(user)
    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "k")
    monkeypatch.setattr(conversation_summary_service.requests, "post", lambda *a, **k: _Resp(500))

    assert conversation_summary_service.generate_summary(app.config, user, str(convo.id)) is None
    assert ConversationSummary.objects(conversation_id=str(convo.id)).first() is None


def test_generate_summary_skips_embedding_when_memory_retrieval_disabled(app, make_user, monkeypatch):
    user = make_user()
    convo = _seed_conversation(user)
    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "k")
    monkeypatch.setitem(app.config, "MEMORY_RETRIEVAL_ENABLED", False)
    monkeypatch.setattr(
        conversation_summary_service.requests, "post",
        lambda *a, **k: _Resp(200, _gemini_text({"summary": "A short summary."})),
    )

    summary = conversation_summary_service.generate_summary(app.config, user, str(convo.id))
    assert summary is not None
    assert ConversationEmbedding.objects(conversation_id=str(convo.id)).first() is None
