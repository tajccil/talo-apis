"""Conversation history: conversations, messages, per-message attachments, and
per-conversation context.

Covers the ChatGPT-style backend: create/list/get conversations, append messages,
nest each message's attachments under it, download a stored file (owner only),
conversation isolation, and that a conversation's own history is loaded and fed
to the assistant.
"""
import io
from datetime import datetime, timedelta, timezone

from app.automation import collect_service, conversation_context, llm_extractor
from app.models.chat_attachment import ChatAttachment
from app.models.chat_message import ROLE_ASSISTANT, ROLE_USER, ChatMessage
from app.models.conversation import Conversation


# --- helpers -------------------------------------------------------------
def _create_convo(client, headers, title=None):
    body = {"title": title} if title else {}
    r = client.post("/api/chat/conversations", json=body, headers=headers)
    assert r.status_code == 201, r.get_json()
    return r.get_json()["conversation_id"]


def _upload(client, headers, *, conversation_id=None, data=b"%PDF-1.4 x",
            filename="doc.pdf", content_type="application/pdf"):
    form = {"file": (io.BytesIO(data), filename, content_type)}
    if conversation_id:
        form["conversation_id"] = conversation_id
    r = client.post("/api/chat/attachments", data=form, headers=headers,
                    content_type="multipart/form-data")
    return r


def _add_message(client, headers, cid, role, text=None, attachment_ids=None):
    body = {"role": role}
    if text is not None:
        body["text"] = text
    if attachment_ids is not None:
        body["attachment_ids"] = attachment_ids
    return client.post(f"/api/chat/conversations/{cid}/messages", json=body, headers=headers)


# --- auth ----------------------------------------------------------------
def test_conversation_endpoints_require_auth(client):
    assert client.post("/api/chat/conversations", json={}).status_code == 401
    assert client.get("/api/chat/conversations").status_code == 401
    assert client.get("/api/chat/conversations/whatever").status_code == 401
    assert Conversation.objects().count() == 0


# --- create / list -------------------------------------------------------
def test_create_and_list_conversations(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    a = _create_convo(client, headers, "First")
    b = _create_convo(client, headers)

    r = client.get("/api/chat/conversations", headers=headers)
    assert r.status_code == 200
    body = r.get_json()
    assert body["count"] == 2
    ids = [c["conversation_id"] for c in body["conversations"]]
    # Most-recently-updated first: b was created after a.
    assert ids == [b, a]
    assert body["conversations"][1]["title"] == "First"


def test_conversations_are_user_scoped(client, make_user, auth_headers):
    h1 = auth_headers(make_user(email="a@example.com"))
    h2 = auth_headers(make_user(email="b@example.com"))
    _create_convo(client, h1, "mine")

    r = client.get("/api/chat/conversations", headers=h2)
    assert r.status_code == 200
    assert r.get_json()["count"] == 0


def test_get_conversation_not_found_for_other_user(client, make_user, auth_headers):
    h1 = auth_headers(make_user(email="a@example.com"))
    h2 = auth_headers(make_user(email="b@example.com"))
    cid = _create_convo(client, h1)

    assert client.get(f"/api/chat/conversations/{cid}", headers=h1).status_code == 200
    assert client.get(f"/api/chat/conversations/{cid}", headers=h2).status_code == 404
    # A malformed id is a clean 404, not a 500.
    assert client.get("/api/chat/conversations/not-an-id", headers=h1).status_code == 404


# --- messages ------------------------------------------------------------
def test_post_message_sets_title_and_bumps_updated_at(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    cid = _create_convo(client, headers)
    convo_before = Conversation.objects(id=cid).first()

    r = _add_message(client, headers, cid, ROLE_USER, "What's the weather in London?")
    assert r.status_code == 201
    assert r.get_json()["role"] == "user"

    convo = Conversation.objects(id=cid).first()
    assert convo.title == "What's the weather in London?"
    assert convo.updated_at >= convo_before.updated_at
    assert ChatMessage.objects(conversation_id=cid).count() == 1


def test_add_message_invalid_role_rejected(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    cid = _create_convo(client, headers)
    r = _add_message(client, headers, cid, "system", "nope")
    assert r.status_code == 400
    assert r.get_json()["error"] == "bad_request"
    assert ChatMessage.objects(conversation_id=cid).count() == 0


def test_add_message_to_missing_conversation_404(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    r = _add_message(client, headers, "deadbeefdeadbeefdeadbeef", ROLE_USER, "hi")
    assert r.status_code == 404


# --- attachments nested per message (the msg1->1, msg2->4 example) -------
def test_attachments_nested_under_their_message(client, app, make_user, auth_headers,
                                                tmp_path, monkeypatch):
    monkeypatch.setitem(app.config, "CHAT_UPLOAD_DIR", str(tmp_path))
    headers = auth_headers(make_user())
    cid = _create_convo(client, headers)

    # Prompt 1: one file.
    a1 = _upload(client, headers, conversation_id=cid, filename="one.pdf").get_json()["attachment_id"]
    m1 = _add_message(client, headers, cid, ROLE_USER, "Here is one file", [a1]).get_json()

    # Prompt 2: four files.
    four = [
        _upload(client, headers, conversation_id=cid, filename=f"f{i}.png",
                content_type="image/png", data=b"\x89PNG x").get_json()["attachment_id"]
        for i in range(4)
    ]
    m2 = _add_message(client, headers, cid, ROLE_USER, "Here are four", four).get_json()

    r = client.get(f"/api/chat/conversations/{cid}", headers=headers)
    assert r.status_code == 200
    body = r.get_json()
    assert body["conversation"]["message_count"] == 2
    msgs = {m["message_id"]: m for m in body["messages"]}
    assert len(msgs[m1["message_id"]]["attachments"]) == 1
    assert len(msgs[m2["message_id"]]["attachments"]) == 4
    # Each attachment is now linked to its message.
    assert msgs[m1["message_id"]]["attachments"][0]["attachment_id"] == a1
    assert {a["attachment_id"] for a in msgs[m2["message_id"]]["attachments"]} == set(four)


def test_upload_with_conversation_id_links_row(client, app, make_user, auth_headers,
                                               tmp_path, monkeypatch):
    monkeypatch.setitem(app.config, "CHAT_UPLOAD_DIR", str(tmp_path))
    headers = auth_headers(make_user())
    cid = _create_convo(client, headers)
    r = _upload(client, headers, conversation_id=cid)
    assert r.status_code == 200
    row = ChatAttachment.objects(id=r.get_json()["attachment_id"]).first()
    assert row.conversation_id == cid
    assert row.message_id is None  # linked to the conversation, not yet a message


def test_upload_with_foreign_conversation_id_404(client, app, make_user, auth_headers,
                                                 tmp_path, monkeypatch):
    monkeypatch.setitem(app.config, "CHAT_UPLOAD_DIR", str(tmp_path))
    h1 = auth_headers(make_user(email="a@example.com"))
    h2 = auth_headers(make_user(email="b@example.com"))
    cid = _create_convo(client, h1)
    r = _upload(client, h2, conversation_id=cid)
    assert r.status_code == 404


# --- attachment metadata + download --------------------------------------
def test_attachment_metadata_and_download(client, app, make_user, auth_headers,
                                          tmp_path, monkeypatch):
    monkeypatch.setitem(app.config, "CHAT_UPLOAD_DIR", str(tmp_path))
    h1 = auth_headers(make_user(email="a@example.com"))
    h2 = auth_headers(make_user(email="b@example.com"))
    aid = _upload(client, h1, data=b"%PDF-1.4 hello").get_json()["attachment_id"]

    meta = client.get(f"/api/chat/attachments/{aid}", headers=h1)
    assert meta.status_code == 200
    assert meta.get_json()["content_type"] == "application/pdf"

    dl = client.get(f"/api/chat/attachments/{aid}/file", headers=h1)
    assert dl.status_code == 200
    assert dl.data == b"%PDF-1.4 hello"
    assert dl.mimetype == "application/pdf"

    # Owner-only: another user can't read the metadata or the file.
    assert client.get(f"/api/chat/attachments/{aid}", headers=h2).status_code == 404
    assert client.get(f"/api/chat/attachments/{aid}/file", headers=h2).status_code == 404


# --- delete --------------------------------------------------------------
def test_delete_conversation_removes_messages_and_attachments(client, app, make_user,
                                                              auth_headers, tmp_path, monkeypatch):
    monkeypatch.setitem(app.config, "CHAT_UPLOAD_DIR", str(tmp_path))
    headers = auth_headers(make_user())
    cid = _create_convo(client, headers)
    aid = _upload(client, headers, conversation_id=cid).get_json()["attachment_id"]
    _add_message(client, headers, cid, ROLE_USER, "hi", [aid])

    r = client.delete(f"/api/chat/conversations/{cid}", headers=headers)
    assert r.status_code == 200
    assert Conversation.objects(id=cid).first() is None
    assert ChatMessage.objects(conversation_id=cid).count() == 0
    assert ChatAttachment.objects(conversation_id=cid).count() == 0


# --- isolation -----------------------------------------------------------
def test_conversations_do_not_share_messages(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    c1 = _create_convo(client, headers)
    c2 = _create_convo(client, headers)
    _add_message(client, headers, c1, ROLE_USER, "in one")

    r2 = client.get(f"/api/chat/conversations/{c2}", headers=headers)
    assert r2.get_json()["messages"] == []
    r1 = client.get(f"/api/chat/conversations/{c1}", headers=headers)
    assert len(r1.get_json()["messages"]) == 1


# --- per-conversation context --------------------------------------------
def test_resolve_referenced_attachment(app, make_user):
    user = make_user()
    convo = Conversation(user_id=str(user.id)).save()
    cid = str(convo.id)
    ChatAttachment(user_id=str(user.id), conversation_id=cid, filename="term.pdf",
                   file_path="/tmp/term.pdf", content_type="application/pdf").save()

    ref = conversation_context.resolve_referenced_attachment(
        "can you use the PDF I uploaded earlier?", user, cid)
    assert ref is not None and ref["filename"] == "term.pdf"

    # No file hint -> no resolution.
    assert conversation_context.resolve_referenced_attachment("what's the weather?", user, cid) is None


def test_resolve_referenced_attachment_prefers_named_type(app, make_user):
    """'the pdf' picks the PDF even when a photo was uploaded more recently."""
    user = make_user()
    convo = Conversation(user_id=str(user.id)).save()
    cid = str(convo.id)
    ChatAttachment(user_id=str(user.id), conversation_id=cid, filename="term.pdf",
                   file_path="/tmp/term.pdf", content_type="application/pdf").save()
    ChatAttachment(user_id=str(user.id), conversation_id=cid, filename="snap.png",
                   file_path="/tmp/snap.png", content_type="image/png").save()

    pdf_ref = conversation_context.resolve_referenced_attachment(
        "summarise the pdf I uploaded", user, cid)
    assert pdf_ref["filename"] == "term.pdf"
    photo_ref = conversation_context.resolve_referenced_attachment(
        "what's in the photo I uploaded?", user, cid)
    assert photo_ref["filename"] == "snap.png"


def test_recent_image_attachments_bounded_oldest_first_images_only(app, make_user):
    """The automatic multi-image memory window: only images (a PDF in between
    is skipped), capped at the given limit, returned oldest-first so Gemini
    reads them in chronological order."""
    user = make_user()
    convo = Conversation(user_id=str(user.id)).save()
    cid = str(convo.id)
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for i in range(3):
        ChatAttachment(user_id=str(user.id), conversation_id=cid, filename=f"img{i}.png",
                       file_path=f"/tmp/img{i}.png", content_type="image/png",
                       created_at=base + timedelta(minutes=i * 2)).save()
        ChatAttachment(user_id=str(user.id), conversation_id=cid, filename=f"doc{i}.pdf",
                       file_path=f"/tmp/doc{i}.pdf", content_type="application/pdf",
                       created_at=base + timedelta(minutes=i * 2 + 1)).save()

    images = conversation_context.recent_image_attachments(user, cid, limit=2)
    assert [a.filename for a in images] == ["img1.png", "img2.png"]


def test_recent_image_attachments_scoped_to_conversation_and_user(app, make_user):
    user_a = make_user(email="user-a@example.com")
    user_b = make_user(email="user-b@example.com")
    convo_a = Conversation(user_id=str(user_a.id)).save()
    convo_b = Conversation(user_id=str(user_a.id)).save()
    ChatAttachment(user_id=str(user_a.id), conversation_id=str(convo_a.id), filename="a.png",
                   file_path="/tmp/a.png", content_type="image/png").save()
    ChatAttachment(user_id=str(user_a.id), conversation_id=str(convo_b.id), filename="b.png",
                   file_path="/tmp/b.png", content_type="image/png").save()

    assert [a.filename for a in conversation_context.recent_image_attachments(user_a, str(convo_a.id))] == ["a.png"]
    assert conversation_context.recent_image_attachments(user_b, str(convo_a.id)) == []


def test_collect_loads_conversation_history(app, make_user, monkeypatch):
    """collect() with a conversation_id feeds that conversation's own history to
    the LLM router, and nothing from another conversation leaks in."""
    user = make_user()
    convo = Conversation(user_id=str(user.id)).save()
    cid = str(convo.id)
    ChatMessage(conversation_id=cid, user_id=str(user.id), role=ROLE_USER,
                text="I'm planning a trip to Paris").save()
    ChatMessage(conversation_id=cid, user_id=str(user.id), role=ROLE_ASSISTANT,
                text="Great, when are you going?").save()
    # A different conversation whose content must NOT appear.
    other = Conversation(user_id=str(user.id)).save()
    ChatMessage(conversation_id=str(other.id), user_id=str(user.id), role=ROLE_USER,
                text="secret from another chat").save()

    captured = {}
    monkeypatch.setattr(llm_extractor, "is_enabled", lambda config: True)
    monkeypatch.setattr(llm_extractor, "route",
                        lambda config, msg, catalog, history=None, now=None: captured.update(history=history) or None)
    monkeypatch.setattr(llm_extractor, "extract_fields",
                        lambda *a, **k: None)
    monkeypatch.setattr(llm_extractor, "phrase_question", lambda *a, **k: None)
    monkeypatch.setattr(llm_extractor, "suggest", lambda config, history, message: [])

    collect_service.collect(user, app.config, "what's the weather there?", None,
                            conversation_id=cid)

    assert "Paris" in captured["history"]
    assert "secret from another chat" not in captured["history"]


def test_collect_without_gemini_returns_deterministic_suggestions(app, make_user):
    """No Gemini key -> deterministic per-tool suggestions, no network."""
    user = make_user()
    out = collect_service.collect(user, app.config, "what's the weather in London?", None)
    assert out["matched"] is True
    assert out["tool"] == "weather_current"
    assert "Show the multi-day forecast" in out["suggestions"]
