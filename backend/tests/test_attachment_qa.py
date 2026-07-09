"""Answering questions about an uploaded file via Gemini vision."""
import types

from app.automation import attachment_qa, collect_service, conversation_context
from app.models.chat_attachment import ChatAttachment


def _attach(user, *, ctype="application/pdf", filename="term-dates.pdf", cid="conv-1"):
    a = ChatAttachment(user_id=str(user.id), conversation_id=cid, filename=filename,
                       file_path="/nonexistent/x", content_type=ctype, status="queued")
    a.save()
    return a


# --- detection -----------------------------------------------------------
def test_attachment_query_target_detects_content_question(app, make_user):
    user = make_user()
    _attach(user)
    assert conversation_context.attachment_query_target("what is in the content", user, "conv-1") is not None
    assert conversation_context.attachment_query_target("summarise this", user, "conv-1") is not None


def test_attachment_query_target_ignores_unrelated_query(app, make_user):
    user = make_user()
    _attach(user)
    assert conversation_context.attachment_query_target("what's the weather in London", user, "conv-1") is None


def test_attachment_query_target_none_without_attachments(app, make_user):
    user = make_user()
    assert conversation_context.attachment_query_target("what is in the content", user, "conv-1") is None


# --- collect routing -----------------------------------------------------
def test_collect_answers_file_question_via_gemini(app, make_user, monkeypatch):
    user = make_user()
    att = _attach(user)
    monkeypatch.setattr(attachment_qa, "answer",
                        lambda *a, **k: "This looks like a school newsletter. Term starts on 2 Sept 2026.")

    r = collect_service.collect(user, app.config, "what is in the content", None, conversation_id="conv-1")
    assert r["matched"] is False
    assert r["reply"] == "attachment"
    assert "school newsletter" in r["message"]
    assert r["referenced_attachment"]["attachment_id"] == str(att.id)


def test_collect_file_question_falls_back_when_unreadable(app, make_user, monkeypatch):
    user = make_user()
    _attach(user, filename="notes.pdf")
    monkeypatch.setattr(attachment_qa, "answer", lambda *a, **k: None)  # e.g. Gemini off

    r = collect_service.collect(user, app.config, "what does this file say", None, conversation_id="conv-1")
    assert r["matched"] is False and r["reply"] == "attachment"
    assert "notes.pdf" in r["message"]


def test_collect_does_not_hijack_normal_query_when_attachment_present(app, make_user):
    user = make_user()
    _attach(user)
    r = collect_service.collect(user, app.config, "what's the weather in London", None, conversation_id="conv-1")
    assert r["matched"] is True
    assert r.get("reply") != "attachment"
    assert r["intent"] == "weather_current"


# --- the Gemini call itself (mocked HTTP) --------------------------------
def test_answer_sends_file_to_gemini_and_returns_text(tmp_path, monkeypatch):
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake pdf bytes")
    att = types.SimpleNamespace(content_type="application/pdf", file_path=str(pdf), filename="doc.pdf")
    config = {"LLM_ASSIST_ENABLED": True, "GEMINI_API_KEY": "k", "GEMINI_MODEL": "gemini-2.5-pro",
              "LLM_TIMEOUT_SECONDS": 20}

    captured = {}

    class Resp:
        status_code = 200

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": "It's a one-page PDF about term dates."}]}}]}

    def fake_post(url, params=None, json=None, timeout=None):
        captured["json"] = json
        captured["timeout"] = timeout
        return Resp()

    monkeypatch.setattr(attachment_qa.requests, "post", fake_post)

    out = attachment_qa.answer(config, att, "what's in this?")
    assert out == "It's a one-page PDF about term dates."
    # The file was actually sent as inline data, and the timeout is generous.
    parts = captured["json"]["contents"][0]["parts"]
    assert any("inline_data" in p and p["inline_data"]["mime_type"] == "application/pdf" for p in parts)
    assert captured["timeout"] >= 45


def test_answer_returns_none_for_unsupported_type(tmp_path, monkeypatch):
    f = tmp_path / "notes.txt"
    f.write_text("hello")
    att = types.SimpleNamespace(content_type="text/plain", file_path=str(f), filename="notes.txt")
    config = {"LLM_ASSIST_ENABLED": True, "GEMINI_API_KEY": "k"}
    # Must not even attempt a request for an unsupported type.
    monkeypatch.setattr(attachment_qa.requests, "post",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not call Gemini")))
    assert attachment_qa.answer(config, att, "what's in this?") is None
    assert "PDF" in attachment_qa.unavailable_message(att)
