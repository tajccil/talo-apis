"""`/api/chat/conversations/<id>/summary` and `.../retrieval-debug` — the
transparency endpoints for Phase 2's memory/retrieval system."""
from __future__ import annotations

from app.models.chat_message import ROLE_ASSISTANT, ChatMessage
from app.models.conversation import Conversation
from app.models.conversation_summary import ConversationSummary


def _create_convo(client, headers):
    r = client.post("/api/chat/conversations", json={}, headers=headers)
    assert r.status_code == 201
    return r.get_json()["conversation_id"]


def test_summary_404_when_none_generated(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    cid = _create_convo(client, headers)
    r = client.get(f"/api/chat/conversations/{cid}/summary", headers=headers)
    assert r.status_code == 404


def test_summary_returns_generated_summary(client, app, make_user, auth_headers):
    user = make_user()
    headers = auth_headers(user)
    cid = _create_convo(client, headers)
    with app.app_context():
        ConversationSummary(conversation_id=cid, user_id=str(user.id), summary="A recap.",
                            topics=["outlook"]).save()

    r = client.get(f"/api/chat/conversations/{cid}/summary", headers=headers)
    assert r.status_code == 200
    assert r.get_json()["summary"] == "A recap."
    assert r.get_json()["topics"] == ["outlook"]


def test_summary_not_visible_to_other_user(client, app, make_user, auth_headers):
    owner = make_user(email="owner@example.com")
    headers_owner = auth_headers(owner)
    cid = _create_convo(client, headers_owner)
    with app.app_context():
        ConversationSummary(conversation_id=cid, user_id=str(owner.id), summary="private recap").save()

    headers_other = auth_headers(make_user(email="other@example.com"))
    r = client.get(f"/api/chat/conversations/{cid}/summary", headers=headers_other)
    assert r.status_code == 404


def test_retrieval_debug_empty_when_nothing_retrieved_yet(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    cid = _create_convo(client, headers)
    r = client.get(f"/api/chat/conversations/{cid}/retrieval-debug", headers=headers)
    assert r.status_code == 200
    assert r.get_json() == {"retrieved_context": [], "memory_used": []}


def test_retrieval_debug_reads_stored_result_from_last_context_reply(client, app, make_user, auth_headers):
    user = make_user()
    headers = auth_headers(user)
    cid = _create_convo(client, headers)
    with app.app_context():
        ChatMessage(
            conversation_id=cid, user_id=str(user.id), role=ROLE_ASSISTANT, kind="text",
            text="We discussed OAuth yesterday.",
            result={"retrieved_context": [{"conversation_id": "c1", "title": "Outlook", "score": 0.9}],
                    "memory_used": ["m1"]},
        ).save()

    r = client.get(f"/api/chat/conversations/{cid}/retrieval-debug", headers=headers)
    assert r.status_code == 200
    data = r.get_json()
    assert data["retrieved_context"][0]["conversation_id"] == "c1"
    assert data["memory_used"] == ["m1"]
    assert "message_id" in data
