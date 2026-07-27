"""A chat conversation: an independent, persistent session for one user.

Each conversation owns its own message history (``ChatMessage``) and keeps its
own context — nothing from one conversation leaks into another. ``title`` is
derived from the first user message when unset. ``updated_at`` is bumped every
time a message is appended so the sidebar can list most-recent first.
"""
from __future__ import annotations

from mongoengine import DateTimeField, DictField, Document, StringField

from app.models.types import utcnow


class Conversation(Document):
    meta = {
        "collection": "conversations",
        "indexes": ["user_id", "-updated_at"],
    }

    user_id = StringField(required=True)
    title = StringField(max_length=200)
    # The provider (google|microsoft) the user has used/chosen in THIS
    # conversation. Once set, provider-neutral routing reuses it instead of
    # re-asking "Google or Microsoft?" every time (see collect_service).
    preferred_provider = StringField(choices=("google", "microsoft"))
    # The Gmail search/read results most recently shown in this conversation
    # (``{"results": [{"message_id", "thread_id", "subject", "from", "date"},
    # ...], "total"?: int, "query"?: str}``), newest-first. ``total`` is the
    # mailbox/match count when known (may exceed len(results) for pagination
    # honesty). Stored server-side (like ``preferred_provider``) rather than in
    # the client-carried ``state`` dict, since a synthesised email answer is a
    # terminal ``matched: false`` reply and the frontend only round-trips
    # ``state`` forward for ``matched: true`` turns -- see
    # app.automation.email_flow / collect_service._recall_email_context.
    email_context = DictField()
    # An unfinished slot-filling action ("Create dinner tomorrow" before the time
    # is known) stashed when the user switches topics, so it survives a prose
    # reply (which drops the client-carried ``state``) and can be resumed later
    # ("continue the dinner event"). Shape: ``{"intent", "collected", "asked",
    # "updated_at"}``. Stored server-side for the same reason as ``email_context``
    # above. See collect_service._recall_pending_action / _remember_pending_action.
    pending_action = DictField()
    # A pending CONFIRMATION the assistant is waiting on ("is this who you meant?
    # (yes/no)", "schedule anyway?", "this / following / series"), stored as the
    # full carried ``state`` (intent + collected + asked + calendar_context). Kept
    # server-side so a client that drops ``state`` for a ``matched: false`` confirm
    # reply can still resume it: the next affirmation ("yes"/"go ahead") is
    # answered against this instead of dead-ending. See
    # collect_service._remember_pending_confirm / _recall_pending_confirm.
    pending_confirm = DictField()
    # The calendar conversation memory (``last_created_event`` / ``last_updated_event``
    # / ``last_viewed_event`` / ``last_search_results``, see event_resolution.py)
    # so a follow-up ("add Jagan", "move it to 5pm") resolves to the event just
    # created even after the terminal, ``matched: true`` executed-write turn — which
    # the frontend does NOT round-trip ``state`` forward from. Stored server-side for
    # the same reason as ``email_context``/``pending_action`` above; the client-carried
    # ``state.calendar_context`` still takes precedence when present (it's freshest).
    # See collect_service._recall_calendar_context / _remember_calendar_context.
    calendar_context = DictField()
    # Versioned typed ConversationState (ActiveResultSet + pending + calendar
    # scalars). Written alongside ``email_context`` / ``calendar_context`` when
    # CONTEXT_AWARE_TOOL_ROUTING_V2 is on; legacy fields remain source of truth
    # when the flag is off. See app.automation.conversation_state.
    conversation_state_v1 = DictField()
    created_at = DateTimeField(default=utcnow)
    updated_at = DateTimeField(default=utcnow)

    def to_public_dict(self, message_count: int | None = None) -> dict:
        out = {
            "conversation_id": str(self.id),
            "title": self.title,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
        if message_count is not None:
            out["message_count"] = message_count
        return out
