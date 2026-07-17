"""A file attached to a turn + a question about its contents must answer about
the file — not fall through to an unrelated automation (the reported bug: an
attached image + "what it saying" returned mail search results).
"""
from __future__ import annotations

import pytest

from app.automation import collect_service
from app.automation.collect_service import _is_attachment_content_question
from app.models.chat_attachment import ChatAttachment


def _attach(user, filename="WhatsApp_Image.jpeg", content_type="image/jpeg"):
    att = ChatAttachment(
        user_id=str(user.id),
        conversation_id="conv-1",
        filename=filename,
        file_path=f"/tmp/{filename}",
        content_type=content_type,
        status="queued",
    ).save()
    return str(att.id)


# --- the exact reported case ---------------------------------------------

def test_attached_image_content_question_answers_about_file_not_mail(app, make_user):
    user = make_user()
    aid = _attach(user)
    result = collect_service.collect(
        user, app.config, "what it saying", state={}, attachment_ids=[aid],
    )
    assert result["matched"] is False
    assert result["reply"] == "attachment_unreadable"
    assert result["referenced_attachment"]["filename"] == "WhatsApp_Image.jpeg"
    # It must NOT have run mail search (or any tool).
    assert "tool" not in result or result.get("tool") is None


def test_attached_file_does_not_hijack_an_explicit_command(app, make_user):
    user = make_user()
    aid = _attach(user)
    # A real command that merely carries a file must still route normally.
    result = collect_service.collect(
        user, app.config, "add an event called Sync tomorrow at 4pm for 1 hour",
        state={}, attachment_ids=[aid],
    )
    # The attachment must not hijack the command into the "can't read file" reply.
    assert result.get("reply") != "attachment_unreadable"


def test_attached_content_question_uses_vision_answer(app, make_user, monkeypatch):
    user = make_user()
    aid = _attach(user)
    # Pretend the multimodal model is available and reads the image.
    monkeypatch.setattr(collect_service.vision, "is_enabled", lambda cfg: True)
    monkeypatch.setattr(
        collect_service.vision, "read_conversation",
        lambda cfg, images, q, history=None: "A photo of a golden retriever on a beach.",
    )
    result = collect_service.collect(
        user, app.config, "tell me about this", state={}, attachment_ids=[aid],
    )
    assert result["matched"] is False
    assert result["reply"] == "attachment_answer"
    assert "golden retriever" in result["message"]
    assert result["referenced_attachment"]["filename"] == "WhatsApp_Image.jpeg"


def test_vision_failure_falls_back_to_honest_reply(app, make_user, monkeypatch):
    user = make_user()
    aid = _attach(user)
    monkeypatch.setattr(collect_service.vision, "is_enabled", lambda cfg: True)
    monkeypatch.setattr(collect_service.vision, "read_conversation", lambda *a, **k: None)
    result = collect_service.collect(
        user, app.config, "what is in this image", state={}, attachment_ids=[aid],
    )
    assert result["reply"] == "attachment_unreadable"


# --- attachments are scoped to their own message (ChatGPT-like) ----------

def test_old_attachment_not_auto_sent_on_unrelated_followup(app, make_user, monkeypatch):
    """The core requirement: a later, unrelated message must NEVER auto-send an
    earlier upload to the model. An image sits in the conversation, but a bare
    follow-up with no attachment THIS turn and no file reference must not invoke
    vision — it falls through to the normal (non-attachment) reply path."""
    user = make_user()
    _attach(user)  # an earlier image already sits in this conversation
    monkeypatch.setattr(collect_service.vision, "is_enabled", lambda cfg: True)
    monkeypatch.setattr(
        collect_service.vision, "read_conversation",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("old attachments must not be auto-sent")),
    )
    result = collect_service.collect(
        user, app.config, "who issued it?", state={}, conversation_id="conv-1",
    )
    # No attachment_answer — vision was never consulted for the old image.
    assert result.get("reply") != "attachment_answer"


def test_only_current_message_attachment_is_sent_not_earlier_ones(app, make_user, monkeypatch):
    """The scoping guarantee: when both an OLD image and a NEW (this-message)
    image exist, only THIS message's file is handed to the model."""
    user = make_user()
    _attach(user, filename="old.jpeg", content_type="image/jpeg")   # earlier upload
    aid = _attach(user, filename="new.jpeg", content_type="image/jpeg")  # this message
    captured = {}
    monkeypatch.setattr(collect_service.vision, "is_enabled", lambda cfg: True)

    def fake_read(cfg, images, q, history=None):
        captured["images"] = images
        return "A new photo."

    monkeypatch.setattr(collect_service.vision, "read_conversation", fake_read)
    result = collect_service.collect(
        user, app.config, "tell me about this", state={}, attachment_ids=[aid], conversation_id="conv-1",
    )
    assert result["reply"] == "attachment_answer"
    assert [p for p, _ in captured["images"]] == ["/tmp/new.jpeg"]  # old.jpeg NOT included


def test_explicit_reference_to_earlier_file_still_works(app, make_user, monkeypatch):
    """A message that explicitly references an earlier upload ('read the pdf I
    uploaded') may still load that file — that's an intentional reference, not a
    silent auto-resend."""
    user = make_user()
    _attach(user, filename="invoice.pdf", content_type="application/pdf")
    monkeypatch.setattr(
        collect_service.attachment_qa, "answer",
        lambda *a, **k: "The PDF is an invoice from Acme Corp.",
    )
    result = collect_service.collect(
        user, app.config, "read the pdf I uploaded", state={}, conversation_id="conv-1",
    )
    assert result["reply"] == "attachment"
    assert "Acme" in result["message"]


def test_automation_command_still_routes_to_tool_with_images_in_window(app, make_user, monkeypatch):
    """Deterministic tool-routing must stay authoritative: a clear automation
    command must never be hijacked into a vision answer just because recent
    images exist in the conversation."""
    user = make_user()
    _attach(user)  # recent image in the same conversation
    # If vision were ever consulted for this message, fail the test loudly.
    monkeypatch.setattr(collect_service.vision, "is_enabled", lambda cfg: True)
    monkeypatch.setattr(
        collect_service.vision, "read_conversation",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("vision must not run for a tool command")),
    )
    result = collect_service.collect(
        user, app.config, "add an event called Sync tomorrow at 4pm for 1 hour",
        state={}, conversation_id="conv-1",
    )
    assert result["matched"] is True
    assert result["tool"] == "calendar_create_event"


def test_content_question_without_attachment_is_not_the_attachment_reply(app, make_user):
    user = make_user()
    # No file attached to the turn → the short-circuit must not fire.
    result = collect_service.collect(user, app.config, "what it saying", state={})
    assert result.get("reply") != "attachment_unreadable"


def test_unknown_attachment_id_is_ignored_not_500(app, make_user):
    user = make_user()
    # A malformed / unknown id must be skipped, never raise.
    result = collect_service.collect(
        user, app.config, "read this", state={},
        attachment_ids=["not-an-object-id", "000000000000000000000000"],
    )
    assert result.get("reply") != "attachment_unreadable"  # nothing resolved → no short-circuit


# --- the detector itself (fast, no DB) -----------------------------------

@pytest.mark.parametrize("msg", [
    "what it saying",
    "what is it saying",
    "what does this say",
    "what's in the image",
    "what is in this picture",
    "read this",
    "read the pdf",
    "describe the photo",
    "explain this image",
    "summarise the document",
    "translate this",
    "what is this",
    "whats this",
    "tell me about this",
    "tell me about this image",
    "who is in this photo",
    "is this a receipt",
    "identify this",
])
def test_detects_attachment_content_questions(msg):
    assert _is_attachment_content_question(msg) is True


@pytest.mark.parametrize("msg", [
    "add a calendar event for tomorrow at 4pm",
    "send an email to the team saying hi",  # "saying" but a clear command
    "what do I have today",
    "find my unread emails",
    "book a meeting with Alex",
    "",
])
def test_ignores_real_commands(msg):
    assert _is_attachment_content_question(msg) is False
