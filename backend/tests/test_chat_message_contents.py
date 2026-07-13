"""``ChatMessage.contents`` (rich multi-part content) and backward compatibility.

Every pre-existing row was written with only the flat ``text`` field; after
adding the optional ``contents`` field, those rows must keep loading and
rendering exactly as before (Mongo has no migrations, so this is guaranteed by
code, not a data backfill).
"""
from app.models.chat_message import CONTENT_IMAGE, CONTENT_TEXT, ChatMessage, MessageContent


def test_new_message_round_trips_contents(app):
    msg = ChatMessage(
        conversation_id="convo-1",
        user_id="user-1",
        role="user",
        kind="content",
        text="Explain this screenshot.",
        contents=[
            MessageContent(type=CONTENT_IMAGE, attachment_id="att-1", mime_type="image/png"),
            MessageContent(type=CONTENT_TEXT, text="Explain this screenshot."),
        ],
    )
    msg.save()

    reloaded = ChatMessage.objects(id=msg.id).first()
    dict_ = reloaded.to_public_dict()

    assert dict_["text"] == "Explain this screenshot."
    assert dict_["contents"] == [
        {"type": CONTENT_IMAGE, "text": None, "attachment_id": "att-1", "mime_type": "image/png"},
        {"type": CONTENT_TEXT, "text": "Explain this screenshot.", "attachment_id": None, "mime_type": None},
    ]


def test_legacy_flat_text_message_has_no_contents(app):
    """A message saved the OLD way (no `contents=` kwarg at all) must load with
    an empty list, never None/AttributeError, and its public dict must expose
    `contents: None` (matching the existing null-when-empty convention already
    used for `result`) while `text` stays exactly as it was."""
    legacy = ChatMessage(
        conversation_id="convo-2",
        user_id="user-1",
        role="assistant",
        kind="text",
        text="Here is your summary.",
    )
    legacy.save()

    reloaded = ChatMessage.objects(id=legacy.id).first()
    assert reloaded.contents == []

    dict_ = reloaded.to_public_dict()
    assert dict_["text"] == "Here is your summary."
    assert dict_["contents"] is None
