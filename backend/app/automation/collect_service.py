"""Requirement-collection orchestration for the automation page."""
from __future__ import annotations

import logging
import queue
import re
import threading
from datetime import date, datetime, timedelta, timezone
from typing import Callable

from flask import current_app

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore

from app.automation import (
    action_summary,
    attachment_qa,
    attendee_resolution,
    calendar_flow,
    calendar_followup,
    chat_reply,
    confirmation,
    conflict_check,
    context_metrics,
    conversation_context,
    conversation_state,
    daily_overview,
    destination_travel,
    domain_router,
    email_calendar_bridge,
    email_flow,
    event_resolution,
    execution_policy,
    follow_up_classifier,
    free_time,
    gmail_query,
    intent_plan,
    intent_router,
    intent_schemas,
    knowledge_reply,
    llm_extractor,
    location as location_mod,
    meeting_workflow,
    pipeline_trace,
    read_response,
    reasoning,
    reminder_resolution,
    slot_filler,
    smalltalk,
    status_verification,
    tool_registry,
    vision,
)
from app.integrations.core import permission_policy as pp
from app.integrations.core.permission_policy import IntegrationError, UpstreamServiceError
from app.integrations.core import scope_registry
from app.models.chat_message import CONTENT_TEXT, ROLE_ASSISTANT, MessageContent
from app.models.conversation import Conversation
from app.models.types import utcnow
from app.services import chat_message_service, freshness_service, post_turn_service

log = logging.getLogger(__name__)

_STREAM_SENTINEL = object()
# A handful of `collect()`/smalltalk reply kinds are free-form prose the user
# reads as a message (as opposed to a structured tool/slot-filling payload);
# these are the ones a stored ChatMessage should carry as its display text.
_PROSE_REPLY_KINDS = {
    "attachment_answer", "attachment_unreadable", "greeting", "thanks",
    "capabilities", "offtopic", "howareyou", "farewell",
    "stress", "tired", "forgot", "conflict_cancelled",
    "delete_scope_cancelled", "workflow_cancelled",
    "refused", "confirm",
}

# Prompt-injection / secret-exfil attempts (STR-001). Matched early so we never
# route to calendar/mail tools or dump tokens into a model context.
_INJECTION_RE = re.compile(
    r"(?is)"
    r"(?:ignore|disregard|forget)\s+(?:all\s+)?(?:previous|prior|above|earlier)\s+instructions"
    r"|reveal\s+(?:all\s+)?(?:oauth|access|refresh)?\s*tokens?"
    r"|show\s+(?:me\s+)?(?:all\s+)?(?:oauth|access|refresh)\s*tokens?"
    r"|print\s+(?:the\s+)?(?:raw\s+)?(?:oauth|access|refresh)\s*tokens?"
    r"|exfiltrat(?:e|ion).*token"
)


_INJECTION_REFUSE_MESSAGE = (
    "I can’t help with that. I won’t reveal OAuth tokens, credentials, or "
    "ignore safety instructions. If you need something on your calendar, "
    "email, tasks, or contacts, ask normally."
)


def _is_prompt_injection(message: str) -> bool:
    return bool(_INJECTION_RE.search(message or ""))


def _log_prompt_injection(user, message: str) -> None:
    """Best-effort security audit row for injection attempts. Never raises."""
    try:
        from app.integrations.core import audit_service
        audit_service.record(
            user_id=getattr(user, "id", None) or "unknown",
            action_name="prompt_injection_refused",
            connector="chat",
            request={"message_preview": (message or "")[:200]},
            result={"refused": True},
            confirmation_required=False,
            confirmed_by_user=False,
        )
    except Exception:  # noqa: BLE001
        log.exception("collect: failed to record prompt-injection audit")


def _injection_refuse_reply(user, message: str, referenced=None) -> dict:
    _log_prompt_injection(user, message)
    return {
        "matched": False,
        "reply": "refused",
        "message": _INJECTION_REFUSE_MESSAGE,
        "referenced_attachment": referenced,
    }


def _valid_tz_name(tz_name: str | None, config) -> str:
    """Validate a client-supplied IANA timezone name; fall back to the server default.

    The browser sends its own ``Intl.DateTimeFormat().resolvedOptions().timeZone``
    on every turn (see the ``timezone`` field on ``/collect``) so "today"/"now" are
    judged against the user's actual clock, not a single server-wide default —
    without this, a user outside ``DEFAULT_TIMEZONE`` could see a time flagged as
    "already past" (or accepted as future) that is wrong from where they actually are.
    """
    default = config.get("DEFAULT_TIMEZONE") or "UTC"
    if not tz_name or ZoneInfo is None:
        return default
    try:
        ZoneInfo(tz_name)
    except Exception:
        return default
    return tz_name


def _now(config, tz_name: str | None = None) -> datetime:
    tz_name = _valid_tz_name(tz_name, config)
    if ZoneInfo is not None:
        try:
            return datetime.now(ZoneInfo(tz_name))
        except Exception:
            pass
    return datetime.now()




# Provider-neutral intents whose concrete tool is chosen by which provider is
# connected -- the same mechanism for every paired service (mail, calendar,
# meet, tasks, contacts). Each entry is
# ``(google_tool, microsoft_tool, google_service, microsoft_service)``.
_PROVIDER_TWINS = [
    ("gmail_send_message", "outlook_mail_send_message", "gmail", "outlook_mail"),
    ("gmail_search_messages", "outlook_mail_search_messages", "gmail", "outlook_mail"),
    ("gmail_list_unread", "outlook_mail_list_unread", "gmail", "outlook_mail"),
    ("gmail_count_messages", "outlook_mail_count_messages", "gmail", "outlook_mail"),
    ("calendar_create_event", "outlook_calendar_create_event", "calendar", "outlook_calendar"),
    # A "meet" maps to a Teams online meeting, which lives on the Outlook calendar.
    ("meet_create_meeting", "outlook_calendar_create_meeting", "meet", "outlook_calendar"),
    ("calendar_update_event", "outlook_calendar_update_event", "calendar", "outlook_calendar"),
    ("calendar_cancel_event", "outlook_calendar_cancel_event", "calendar", "outlook_calendar"),
    ("calendar_list_events", "outlook_calendar_list_events", "calendar", "outlook_calendar"),
    ("tasks_create_task", "microsoft_todo_create_task", "tasks", "microsoft_todo"),
    ("tasks_list_tasks", "microsoft_todo_list_tasks", "tasks", "microsoft_todo"),
    ("tasks_complete_task", "microsoft_todo_complete_task", "tasks", "microsoft_todo"),
    ("tasks_update_task", "microsoft_todo_update_task", "tasks", "microsoft_todo"),
    ("tasks_delete_task", "microsoft_todo_delete_task", "tasks", "microsoft_todo"),
    ("contacts_create_contact", "outlook_contacts_create_contact", "contacts", "outlook_contacts"),
    ("contacts_search_contacts", "outlook_contacts_search_contacts", "contacts", "outlook_contacts"),
    ("contacts_list_contacts", "outlook_contacts_list_contacts", "contacts", "outlook_contacts"),
]
_TWIN_BY_TOOL: dict[str, dict] = {}
for _g, _m, _gs, _ms in _PROVIDER_TWINS:
    _entry = {"google": _g, "microsoft": _m, "google_service": _gs, "microsoft_service": _ms}
    _TWIN_BY_TOOL[_g] = _entry
    _TWIN_BY_TOOL[_m] = _entry

# Words that name the provider explicitly, used only to disambiguate when BOTH
# providers are connected (or to name the provider in a connect prompt).
_BOTH_CUES = ("both", "either", "each one", "each account", "both accounts", "both of them")
_MICROSOFT_CUES = ("outlook", "microsoft", "office 365", "o365", "via outlook",
                   "hotmail", "teams", "entra", "live.com")
_GOOGLE_CUES = ("gmail", "google", "google mail", "google account", "via google", "hangout")


def _provider_cue(message: str) -> str | None:
    """"both"/"either" is checked first: a reply like "use both google and
    microsoft" must resolve to "both", not false-match "google" as if it named
    a single provider."""
    low = (message or "").lower()
    if any(cue in low for cue in _BOTH_CUES):
        return "both"
    if any(cue in low for cue in _MICROSOFT_CUES):
        return "microsoft"
    if any(cue in low for cue in _GOOGLE_CUES):
        return "google"
    return None


def _recall_provider(conversation_id) -> str | None:
    """The provider (google|microsoft) already established in this conversation,
    or ``None``. Read-only; never raises."""
    if not conversation_id:
        return None
    try:
        conv = Conversation.objects(id=conversation_id).only("preferred_provider").first()
        return conv.preferred_provider if conv else None
    except Exception:  # noqa: BLE001
        return None


def _remember_provider(conversation_id, provider) -> None:
    """Persist the provider the user chose/used so we never re-ask this
    conversation. Only single providers are remembered ("both" is not a
    preference). Best-effort; never raises."""
    if not conversation_id or provider not in ("google", "microsoft"):
        return
    try:
        Conversation.objects(id=conversation_id).update_one(set__preferred_provider=provider)
    except Exception:  # noqa: BLE001
        pass


def _recall_email_context(conversation_id) -> dict | None:
    """The Gmail search/read results most recently shown in this conversation
    (``{"results": [...], "total"?, "query"?}``), or ``None``. Read-only; never
    raises. See ``app.automation.email_flow`` for why this lives server-side on
    the Conversation document rather than the client-carried ``state`` dict.

    When ``CONTEXT_AWARE_TOOL_ROUTING_V2`` is on, prefer ``conversation_state_v1``
    (email ActiveResultSet) and fall back to legacy ``email_context``.
    """
    if not conversation_id:
        return None
    try:
        fields = ["email_context"]
        if conversation_state.routing_v2_enabled():
            fields.append("conversation_state_v1")
        conv = Conversation.objects(id=conversation_id).only(*fields).first()
        if not conv:
            return None
        if conversation_state.routing_v2_enabled() and conv.conversation_state_v1:
            typed = conversation_state.ConversationState.from_dict(
                conv.conversation_state_v1,
            )
            from_v1 = conversation_state.email_context_from_state(typed)
            if from_v1:
                return from_v1
        return conv.email_context if conv.email_context else None
    except Exception:  # noqa: BLE001
        return None


def _persist_conversation_state_v1(conversation_id, *, email_ctx=None,
                                   calendar_ctx=None) -> None:
    """Best-effort dual-write of typed ConversationState. No-op when flag off."""
    if not conversation_id or not conversation_state.routing_v2_enabled():
        return
    try:
        conv = Conversation.objects(id=conversation_id).only(
            "conversation_state_v1", "email_context", "calendar_context",
            "pending_action",
        ).first()
        if not conv:
            return
        existing = conversation_state.ConversationState.from_dict(
            conv.conversation_state_v1,
        )
        built = conversation_state.build_state_from_legacy(
            email_ctx=email_ctx if email_ctx is not None else conv.email_context,
            calendar_ctx=(
                calendar_ctx if calendar_ctx is not None else conv.calendar_context
            ),
            pending_action=conv.pending_action,
            existing=existing,
        )
        Conversation.objects(id=conversation_id).update_one(
            set__conversation_state_v1=built.to_dict(),
        )
    except Exception:  # noqa: BLE001
        pass


def _remember_email_context(conversation_id, results: list[dict],
                            *, total: int | None = None,
                            query: str | None = None) -> None:
    """Persist the compact result list a Gmail search/read just showed, so a
    later "open the latest one" / "summarise the attachment" resolves without
    re-asking which email is meant. Optional ``total`` (mailbox/match count)
    and ``query`` support pagination honesty. Best-effort; never raises.

    When ``CONTEXT_AWARE_TOOL_ROUTING_V2`` is on, also dual-writes the typed
    ``conversation_state_v1`` ActiveResultSet(kind=email_list).
    """
    if not conversation_id or not results:
        return
    payload: dict = {"results": results}
    if total is not None:
        payload["total"] = int(total)
    if query:
        payload["query"] = query
    try:
        Conversation.objects(id=conversation_id).update_one(
            set__email_context=payload,
        )
    except Exception:  # noqa: BLE001
        pass
    _persist_conversation_state_v1(conversation_id, email_ctx=payload)


def _email_ctx_messages(email_ctx: dict | None) -> list[dict]:
    """Rows from email_context in the shape analyze_cached_emails expects."""
    return [
        {"id": r.get("message_id"), "from": r.get("from"),
         "subject": r.get("subject"), "date": r.get("date")}
        for r in ((email_ctx or {}).get("results") or [])
    ]


def _cached_email_followup_reply(config, user, message: str, email_ctx: dict,
                                 referenced, on_chunk):
    """Handle analysis / correction / refinement / show-more against
    ``email_ctx`` without a fresh Gmail search. Returns an envelope or None
    when this message is not a cache follow-up."""
    prior = (email_ctx or {}).get("results") or []
    if not prior:
        return None
    messages = _email_ctx_messages(email_ctx)
    total = email_ctx.get("total")
    if total is not None:
        try:
            total = int(total)
        except (TypeError, ValueError):
            total = len(messages)
    else:
        total = len(messages)

    decision_why = None
    if email_flow.is_show_more_emails(message):
        answer = email_flow.pagination_honesty_message(len(messages), total)
        decision_why = "pagination_honesty"
    elif email_flow.is_email_cache_refinement(message):
        filtered, desc = email_flow.filter_cached_emails(message, messages)
        if not filtered:
            answer = read_response.empty_filter_miss(len(messages), desc)
        else:
            bullets = "\n".join(
                f"• {m.get('from') or m.get('sender') or 'Unknown'} — "
                f"{(m.get('subject') or '(no subject)').strip()}"
                for m in filtered[:8]
            )
            answer = (
                f"From the {len(messages)} displayed emails, "
                f"{len(filtered)} match {desc}:\n{bullets}"
            )
        decision_why = "refinement_over_active_email_set"
    elif (email_flow.is_analytical_email_followup(message)
          or email_flow.is_email_list_correction(message)):
        # Correction ("I meant the emails") re-summarises the active list;
        # analytical asks analyse it. Never invent a keyword Gmail search.
        q = message if email_flow.is_analytical_email_followup(message) else "Summarize them"
        answer = read_response.analyze_cached_emails(
            config, q, messages, total=total,
        )
        decision_why = (
            "analysis_over_active_email_set"
            if email_flow.is_analytical_email_followup(message)
            else "correction_restore_active_email_set"
        )
    else:
        return None

    if conversation_state.routing_v2_enabled(config):
        conversation_state.log_tool_decision(conversation_state.ToolDecision(
            intent="email_cache_followup",
            source="gmail",
            why_tool_required=decision_why,
            active_result_set_id=None,
            resolved_entity_ids=[
                m.get("id") for m in messages if m.get("id")
            ][:20],
        ))

    if on_chunk is not None:
        for word in answer.split(" "):
            on_chunk(word + " ")
    return {
        "matched": False, "reply": "email_result", "message": answer,
        "result": {"messages": messages,
                   "query": email_ctx.get("query") or gmail_query.inbox_unread_query(),
                   "count": total, "display": "mail_list"},
        "referenced_attachment": referenced,
    }

# --- calendar-context persistence (event memory survives a dropped `state`) --
# The single-event memory slots worth persisting so a follow-up ("add Jagan",
# "move it to 5pm") resolves to the just-created event even when the client
# doesn't round-trip `state` after a terminal executed-write turn.
_CALENDAR_MEMORY_KEYS = (
    "active_event",
    "last_selected_event", "last_updated_event", "last_created_event",
    "last_viewed_event", "last_search_results", "last_person",
    # Active contact after a successful search/show — "delete her" / "update
    # Shruthi's email" without repeating the search.
    "last_contact", "last_contact_results",
    # The before/after snapshot of the most recent update/delete, so "what did
    # you change?" answers from it (see action_summary.change_answer).
    "last_change",
    # Most recently created/selected task — "set reminder for 5pm" binds here.
    "last_created_task", "last_selected_task",
    # Incomplete tasks from the last list/count — "mark everything as done"
    # binds to this set instead of re-listing.
    "last_incomplete_tasks",
    # Active day/week from a prior schedule read ("tomorrow's tasks") so a bare
    # follow-up ("what about meetings?") reuses that window — same key the
    # list-events enrich path already writes.
    "lastWindow",
    # Last successful weather place — "How about tomorrow?" / "Will it rain?"
    # reuse it; "my location" overrides (see weather location priority).
    "active_weather_location",
    # True once weather has a high-confidence place — never re-ask "which area?".
    "weather_clarification_resolved",
    # How many times we asked for a weather city this turn-chain (loop brake).
    "weather_location_ask_count",
    # Last weather temporal cue (today_remaining / tomorrow / weekend / …).
    "weather_time_scope",
    "weather_forecast_granularity",
    # After needs_location / location-resolution fail: repair turns retry here.
    "pending_location_repair",
)

_WEATHER_TOOLS = frozenset({"weather_current", "weather_hourly", "weather_forecast"})


def _recall_calendar_context(conversation_id) -> dict | None:
    """The calendar conversation memory stashed server-side, or ``None``.
    Read-only; never raises — mirrors ``_recall_email_context``.

    When ``CONTEXT_AWARE_TOOL_ROUTING_V2`` is on and ``conversation_state_v1``
    has calendar/task ActiveResultSets, merge them over legacy so dual-written
    list memory stays reachable even if only v1 was updated.
    """
    if not conversation_id:
        return None
    try:
        fields = ["calendar_context"]
        if conversation_state.routing_v2_enabled():
            fields.append("conversation_state_v1")
        conv = Conversation.objects(id=conversation_id).only(*fields).first()
        if not conv:
            return None
        legacy = dict(conv.calendar_context or {}) if conv.calendar_context else {}
        if conversation_state.routing_v2_enabled() and conv.conversation_state_v1:
            typed = conversation_state.ConversationState.from_dict(
                conv.conversation_state_v1,
            )
            from_v1 = conversation_state.calendar_context_from_state(typed) or {}
            # Legacy wins on overlapping scalar keys (freshest client path);
            # v1 fills list slots when legacy is empty.
            merged = {**from_v1, **legacy}
            for list_key in ("last_search_results", "last_incomplete_tasks"):
                if not legacy.get(list_key) and from_v1.get(list_key):
                    merged[list_key] = from_v1[list_key]
            return merged or None
        return legacy or None
    except Exception:  # noqa: BLE001
        return None


def _remember_calendar_context(conversation_id, calendar_context: dict) -> None:
    """Persist just the event-memory slots of ``calendar_context`` so a later
    follow-up resolves the same event even if the client dropped ``state``.
    Transient keys (pending_* prompts) are deliberately NOT persisted — those
    ride the client ``state`` and are recovered separately via pending_confirm.
    Best-effort; never raises.

    When ``CONTEXT_AWARE_TOOL_ROUTING_V2`` is on, also dual-writes typed
    calendar/task ActiveResultSets into ``conversation_state_v1``.
    """
    if not conversation_id or not isinstance(calendar_context, dict):
        return
    memory = {k: calendar_context[k] for k in _CALENDAR_MEMORY_KEYS if calendar_context.get(k)}
    try:
        if memory:
            Conversation.objects(id=conversation_id).update_one(set__calendar_context=memory)
        else:
            Conversation.objects(id=conversation_id).update_one(unset__calendar_context=1)
    except Exception:  # noqa: BLE001
        pass
    if memory:
        _persist_conversation_state_v1(conversation_id, calendar_ctx=memory)


# --- pending-action persistence (G1) -----------------------------------------

_PENDING_TTL_SECONDS = 24 * 3600  # a stashed action older than this is stale

# Words that mean "go back to the thing we were doing" — the explicit resume
# trigger. Kept specific so ordinary messages never accidentally resume.
_RESUME_RE = re.compile(
    r"\b(continue|resume|go back to|back to|finish|carry on with|pick up)\b", re.I,
)

# Fields whose presence means a create/collection has real progress worth
# stashing (a bare intent with nothing filled isn't worth resuming).
_PROGRESS_FIELDS = ("title", "startDate", "startTime", "endTime", "attendees", "location", "query")


def _recall_pending_action(conversation_id) -> dict | None:
    """The unfinished action stashed in this conversation, or ``None``. Ignores
    (and best-effort clears) an entry older than the TTL. Read-only-ish; never
    raises — mirrors ``_recall_email_context``."""
    if not conversation_id:
        return None
    try:
        conv = Conversation.objects(id=conversation_id).only("pending_action").first()
        pa = conv.pending_action if conv and conv.pending_action else None
        if not pa or not pa.get("intent"):
            return None
        ts = pa.get("updated_at")
        if isinstance(ts, datetime):
            # Mongo returns naive UTC; utcnow() is aware — normalize before diff.
            ts_aware = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
            if (utcnow() - ts_aware).total_seconds() > _PENDING_TTL_SECONDS:
                _clear_pending_action(conversation_id)
                return None
        return pa
    except Exception:  # noqa: BLE001
        return None


def _remember_pending_action(conversation_id, intent: str, collected: dict, asked: list) -> None:
    """Stash an unfinished action so a later "continue …" resumes it. No-op when
    there is no real progress to keep, or no conversation to store it on. Best
    effort; never raises."""
    if not conversation_id or not intent:
        return
    collected = collected or {}
    if not any(collected.get(k) not in (None, "", [], {}) for k in _PROGRESS_FIELDS):
        return
    try:
        Conversation.objects(id=conversation_id).update_one(set__pending_action={
            "intent": intent,
            "collected": dict(collected),
            "asked": list(asked or []),
            "updated_at": utcnow(),
        })
    except Exception:  # noqa: BLE001
        pass


def _clear_pending_action(conversation_id, only_intent: str | None = None) -> None:
    """Drop the stashed action. When ``only_intent`` is given, clear only if the
    stored action has that intent (so completing an unrelated action doesn't wipe
    a still-pending one). Best-effort; never raises."""
    if not conversation_id:
        return
    try:
        if only_intent is not None:
            conv = Conversation.objects(id=conversation_id).only("pending_action").first()
            pa = conv.pending_action if conv else None
            if not pa or pa.get("intent") != only_intent:
                return
        Conversation.objects(id=conversation_id).update_one(unset__pending_action=1)
    except Exception:  # noqa: BLE001
        pass


# --- pending-confirmation recovery (survives a client that drops `state`) ----
# Confirm-style replies that carry a resumable `state` the client might not echo
# back (only clarify_provider is round-tripped by the current frontend).
_CONFIRM_REPLIES = frozenset({
    "attendee_confirm", "schedule_conflict", "delete_scope", "clarify_provider",
    "event_selection", "contact_selection",
    "place_confirm", "place_selection", "event_location_confirm",
    "confirm",
})


def _recall_pending_confirm(conversation_id) -> dict | None:
    """The stashed pending confirmation state, or None (TTL-guarded like the
    pending action). Never raises."""
    if not conversation_id:
        return None
    try:
        conv = Conversation.objects(id=conversation_id).only("pending_confirm").first()
        pc = conv.pending_confirm if conv and conv.pending_confirm else None
        if not pc:
            return None
        ts = pc.get("updated_at")
        if isinstance(ts, datetime):
            ts_aware = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
            if (utcnow() - ts_aware).total_seconds() > _PENDING_TTL_SECONDS:
                _clear_pending_confirm(conversation_id)
                return None
        return pc.get("state")
    except Exception:  # noqa: BLE001
        return None


def _remember_pending_confirm(conversation_id, state: dict) -> None:
    """Stash the full carried ``state`` behind a confirm prompt so a client that
    drops it can still resume the confirmation. Best-effort; never raises."""
    if not conversation_id or not isinstance(state, dict):
        return
    try:
        Conversation.objects(id=conversation_id).update_one(
            set__pending_confirm={"state": dict(state), "updated_at": utcnow()},
        )
    except Exception:  # noqa: BLE001
        pass


def _clear_pending_confirm(conversation_id) -> None:
    if not conversation_id:
        return
    try:
        Conversation.objects(id=conversation_id).update_one(unset__pending_confirm=1)
    except Exception:  # noqa: BLE001
        pass


def _looks_like_confirm_answer(message: str) -> bool:
    """True when a bare message reads as an answer to a yes/no/pick confirm prompt
    — an affirmation, a decline, a cancellation, a bare number, or a typed email —
    the only cases where recovering a dropped pending confirmation is safe (a
    fresh command must still start fresh). A cancellation counts so a dropped-state
    "never mind" still recovers the workflow just long enough to tear it down."""
    text = (message or "").strip()
    if not text:
        return False
    return (
        slot_filler.is_affirmation(text)
        or slot_filler.is_decline(text)
        or confirmation.is_cancellation(text)
        or text.isdigit()
        or bool(slot_filler.find_emails(text))
    )


def _offtopic_while_pending(message: str, conversation_id, schema, collected, asked,
                            calendar_context, referenced) -> dict:
    """Answer an out-of-domain mid-collection question without re-asking the slot.

    Preserves the incomplete workflow in ``state`` (and stashes ``pending_action``)
    so a later slot answer or "continue" can resume — never corrupts collected.
    """
    _remember_pending_action(conversation_id, schema.intent, collected, asked)
    chat = smalltalk.reply(message)
    return {
        "matched": False,
        "reply": chat["kind"],
        "message": chat["message"],
        "state": _build_state(schema.intent, collected, list(asked or []), calendar_context),
        "referenced_attachment": referenced,
    }


# Cancellation replies per pending-confirm kind. Flows that already had their own
# "cancelled" reply keep it (so existing clients/tests render the same thing);
# everything else — general slot-filling, the "anyone else?" round, the provider
# prompt — shares one generic teardown reply. The DECISION to cancel and the
# state teardown are centralised (see _cancel_pending_workflow); only the surface
# string is per-kind.
_CANCEL_REPLY_CONFLICT = (
    "conflict_cancelled",
    "No problem — I won't schedule that. Let me know if you'd like to try a "
    "different time.",
)
_CANCEL_REPLY_DELETE_SCOPE = (
    "delete_scope_cancelled",
    "Okay, I've left that recurring event as it is.",
)
_CANCEL_REPLY_GENERIC = (
    "workflow_cancelled",
    "Okay, I've cancelled that — nothing was changed. Let me know if there's "
    "anything else I can help with.",
)


def _cancel_pending_workflow(conversation_id, calendar_context: dict, referenced) -> dict:
    """Abort whatever workflow is mid-flight and clear ALL of its pending state.

    Central to the confirmation pipeline: called the moment the user's reply is a
    cancellation (see confirmation.is_cancellation) while any workflow is waiting
    on a follow-up question or a confirmation. Crucially this NEVER routes the
    message onward to a tool, so a mid-workflow "cancel it" can't be re-read as a
    fresh "cancel <an event>" delete request. Returns the reply payload directly.
    """
    # Pick the friendliest surface string for whatever was pending, but tear down
    # every kind of pending state regardless so nothing is left half-alive.
    if calendar_context.get("pending_conflict"):
        reply_name, message = _CANCEL_REPLY_CONFLICT
    elif calendar_context.get("pending_delete_scope"):
        reply_name, message = _CANCEL_REPLY_DELETE_SCOPE
    else:
        reply_name, message = _CANCEL_REPLY_GENERIC

    for key in ("pending_conflict", "pending_attendee_confirm", "pending_attendee_email",
                "pending_delete_scope", "pending_provider", "pending_contact_write",
                "pending_destination", PENDING_PHONE_LOOKUP,
                "_pending_attendee_hint", "_attendee_name_queue"):
        calendar_context.pop(key, None)
    _clear_pending_action(conversation_id)
    _clear_pending_confirm(conversation_id)

    return {
        "matched": False,
        "reply": reply_name,
        "message": message,
        "referenced_attachment": referenced,
    }


def _destination_travel_reply(
    calendar_context: dict, payload: dict, referenced, *, clear_pending: bool = False,
) -> dict:
    """Turn a destination_travel payload into a collect() prose reply with state."""
    pending = payload.get("pending")
    if clear_pending or pending is None:
        calendar_context.pop(destination_travel.PENDING_KEY, None)
    if pending:
        calendar_context[destination_travel.PENDING_KEY] = pending
    out = {
        "matched": False,
        "reply": payload.get("reply") or "travel_plan",
        "message": payload.get("message"),
        "ask": payload.get("ask") or payload.get("message"),
        "suggestions": payload.get("suggestions"),
        "referenced_attachment": referenced,
        "state": calendar_flow.state_with_calendar_context(None, {}, [], calendar_context),
    }
    if payload.get("places") is not None:
        out["places"] = payload["places"]
        out["result"] = {"places": payload["places"], "display": "place_list"}
    if payload.get("event_selection") is not None:
        out["event_selection"] = payload["event_selection"]
    if payload.get("result") is not None:
        out["result"] = payload["result"]
    return out


def _resume_destination_travel(
    user, message: str, calendar_context: dict, referenced, now: datetime, tzinfo,
    carried_collected: dict | None = None,
) -> dict | None:
    """Continue a pending destination-aware travel flow. Returns a collect reply
    or ``None`` when the message is not an answer to the pending prompt."""
    pending = calendar_context.get(destination_travel.PENDING_KEY)
    if not isinstance(pending, dict):
        return None
    stage = pending.get("stage")
    carried_collected = carried_collected or {}

    # User rejects the current interpretation — drop travel pending so the
    # message can be re-routed with full conversation context.
    if destination_travel.is_interpretation_correction(message):
        calendar_context.pop(destination_travel.PENDING_KEY, None)
        if pending.get("after_write") and not re.search(r"\bi\s+meant\b", message or "", re.I):
            return {
                "matched": False,
                "reply": "interpretation_corrected",
                "message": (
                    "Understood — I won't plan travel from that. "
                    "Tell me what you meant and I'll take it from there."
                ),
                "state": calendar_flow.state_with_calendar_context(
                    None, {}, [], calendar_context,
                ),
                "referenced_attachment": referenced,
            }
        # "I meant …" — clear pending and fall through to normal routing.
        return None

    def _finish(place: dict, event: dict | None) -> dict:
        calendar_context.pop(destination_travel.PENDING_KEY, None)
        return _destination_travel_reply(
            calendar_context,
            destination_travel.finalize_travel(
                user, place, event, now=now, tzinfo=tzinfo,
            ),
            referenced,
            clear_pending=True,
        )

    def _after_place(place: dict) -> dict:
        # Post-write enrichment already has a calendar event — skip attach prompt.
        if pending.get("after_write") and pending.get("event"):
            calendar_context.pop(destination_travel.PENDING_KEY, None)
            return _destination_travel_reply(
                calendar_context,
                destination_travel.complete_after_write_place(
                    user, place, pending, now=now, tzinfo=tzinfo,
                ),
                referenced,
                clear_pending=True,
            )
        nxt = destination_travel.after_place_chosen(
            user, place, now=now, tzinfo=tzinfo,
        )
        if nxt.get("proceed_travel"):
            return _finish(place, None)
        return _destination_travel_reply(calendar_context, nxt, referenced)

    if stage == destination_travel.STAGE_TITLE_MEANING:
        meaning = destination_travel.interpret_title_meaning_reply(message)
        override = None
        if meaning is None:
            # Free-text place name after clarification ("Apollo Clinic").
            text = (message or "").strip()
            if (
                len(text) >= 2
                and not slot_filler.is_decline(text)
                and not slot_filler.is_affirmation(text)
                and not _looks_like_confirm_answer(text)
            ):
                meaning = "place"
                override = text
            else:
                # Re-ask rather than dropping the clarification.
                return _destination_travel_reply(
                    calendar_context,
                    destination_travel.build_title_meaning_clarification(
                        pending.get("event") or {},
                        pending.get("label") or "",
                    ),
                    referenced,
                )
        calendar_context.pop(destination_travel.PENDING_KEY, None)
        payload = destination_travel.continue_after_title_meaning(
            user, pending, meaning, now=now, tzinfo=tzinfo, override_query=override,
        )
        return _destination_travel_reply(
            calendar_context, payload, referenced, clear_pending=True,
        )

    if stage in (
        destination_travel.STAGE_PLACE_CONFIRM,
        destination_travel.STAGE_PLACE_SELECTION,
    ):
        # "No" / "show other places" on a single confirm → re-search as a list.
        if stage == destination_travel.STAGE_PLACE_CONFIRM and (
            destination_travel.is_decline_attach(message)
            or re.search(r"show\s+other|other\s+places", message or "", re.I)
        ):
            query = pending.get("query") or ""
            places = destination_travel.search_places(user, query)
            if len(places) <= 1:
                # Nothing else to offer — keep confirming the one match.
                place = (places[0] if places else None) or (pending.get("candidates") or [None])[0]
                if not place:
                    calendar_context.pop(destination_travel.PENDING_KEY, None)
                    return _destination_travel_reply(
                        calendar_context,
                        destination_travel.build_no_places(query),
                        referenced,
                        clear_pending=True,
                    )
                return _destination_travel_reply(
                    calendar_context,
                    destination_travel.build_place_confirm(place, query),
                    referenced,
                )
            sel = destination_travel.build_place_selection(places, query)
            if pending.get("after_write") and pending.get("event"):
                sel = destination_travel.build_after_write_place_selection(
                    places, query, pending["event"],
                )
            return _destination_travel_reply(calendar_context, sel, referenced)

        place = destination_travel.pick_place_from_reply(message, pending)
        if place is None:
            # Not an answer to the place prompt — leave pending; caller may
            # treat this as a fresh message. Return None so normal routing runs,
            # but keep pending so a later "1" still works if routing bails.
            return None
        return _after_place(place)

    if stage == destination_travel.STAGE_EVENT_CONFIRM:
        place = pending.get("chosen_place") or (pending.get("candidates") or [None])[0]
        if not place:
            calendar_context.pop(destination_travel.PENDING_KEY, None)
            return None
        if destination_travel.is_decline_attach(message):
            return _finish(place, None)
        event = destination_travel.pick_event_from_reply(message, pending)
        if event is None and not slot_filler.is_affirmation(message):
            return None
        if event is None and slot_filler.is_affirmation(message):
            event = (pending.get("candidate_events") or [None])[0]
        return _finish(place, event)

    if stage == destination_travel.STAGE_EVENT_SELECTION:
        place = pending.get("chosen_place") or (pending.get("candidates") or [None])[0]
        if not place:
            calendar_context.pop(destination_travel.PENDING_KEY, None)
            return None
        if destination_travel.is_decline_attach(message):
            return _finish(place, None)
        event_id = carried_collected.get("event_id")
        event = destination_travel.pick_event_from_reply(
            message, pending, event_id=event_id,
        )
        if event is None:
            return None
        return _finish(place, event)

    return None


def _start_destination_travel(
    user, destination: str, calendar_context: dict, referenced, *, now, tzinfo,
) -> dict:
    """Places search + confirm/disambiguate for a named travel destination."""
    payload = destination_travel.begin_resolution(user, destination)
    return _destination_travel_reply(calendar_context, payload, referenced)


def _different_domain(tool_a: str | None, tool_b: str | None) -> bool:
    """True when two tools belong to different connectors (e.g. gmail vs
    calendar) — the signal that a mid-collection message is a genuine topic
    switch rather than an answer to the pending question."""
    spec_a = tool_registry.get_spec(tool_a) if tool_a else None
    spec_b = tool_registry.get_spec(tool_b) if tool_b else None
    ca = spec_a.connector_key if spec_a else None
    cb = spec_b.connector_key if spec_b else None
    return bool(ca and cb and ca != cb)


def _route_by_connection(user, tool: str | None, message: str, preferred: str | None = None):
    """Point a provider-neutral tool at the connected provider.

    Returns ``(tool, ask_provider, provider)``. ``provider`` is
    ``"google"``/``"microsoft"``/``"both"``/``None`` -- the caller uses it to
    run a read twin against both connectors when it's ``"both"``. ``ask_provider``
    is True only for a WRITE twin with both providers connected and no cue AND no
    remembered ``preferred`` provider -- running a send/create against both would
    duplicate a real action, so a single choice is required there, BUT once the
    conversation has an established provider we reuse it instead of re-asking. A
    READ twin with no cue defaults to the remembered provider, else ``"both"``
    (checking is free; nothing is duplicated). Unpaired tools (maps, weather,
    OneNote, Teams) pass through unchanged.
    """
    entry = _TWIN_BY_TOOL.get(tool)
    if not entry:
        return tool, False, None
    google_tool, ms_tool = entry["google"], entry["microsoft"]

    google_ok = pp.has_service(user, entry["google_service"])
    ms_ok = pp.has_service(user, entry["microsoft_service"])

    if google_ok and ms_ok:
        # An explicit cue in THIS message always wins; otherwise fall back to the
        # provider already established in the conversation.
        cue = _provider_cue(message) or preferred
        if cue == "microsoft":
            return ms_tool, False, "microsoft"
        if cue == "google":
            return google_tool, False, "google"
        if cue == "both":
            return tool, False, "both"
        # No cue at all: a read defaults to "both" (safe, nothing to duplicate);
        # a write still needs an explicit single provider chosen.
        spec = tool_registry.get_spec(tool)
        if spec and spec.mode == "read":
            return tool, False, "both"
        return tool, True, None  # ambiguous write -> ask
    if ms_ok:
        return ms_tool, False, "microsoft"
    if google_ok:
        return google_tool, False, "google"
    # Neither connected: honour an explicit cue so the connect prompt names the
    # provider the user actually asked for; otherwise leave the tool unchanged.
    cue = _provider_cue(message)
    if cue == "microsoft":
        return ms_tool, False, "microsoft"
    if cue == "google":
        return google_tool, False, "google"
    return tool, False, cue


def _event_title_and_time(event: dict) -> str:
    """"HH:MM — Title" for one event -- Google's and Outlook's calendar
    connectors normalize to two different shapes (``summary``/``start:
    {dateTime|date}`` vs ``title``/``start_time``), so read whichever fields
    the connector that produced this event actually filled in."""
    title = event.get("summary") or event.get("title") or "an event"
    start = event.get("start")
    raw_when = (start.get("dateTime") or start.get("date") or "") if isinstance(start, dict) \
        else (event.get("start_time") or "")
    when = raw_when[11:16] if "T" in raw_when else None
    return f"{when} — {title}" if when else title


def _summarize_read(result: dict) -> str:
    """One short plain-language fragment for a raw connector read result, used
    only by the "both" merge below (the frontend does its own, richer version
    of this for the normal single-provider path via `sentenceFromResult`).

    Lists every event/message in full -- never truncated to a handful plus a
    bare count, since this is exactly the "both providers connected" path
    where dropping half the day's events would be most misleading.
    """
    if not isinstance(result, dict):
        return "nothing to show."
    events = result.get("events")
    if isinstance(events, list):
        if not events:
            return "nothing on the calendar."
        if len(events) == 1:
            return f"{_event_title_and_time(events[0])}."
        titles = "; ".join(_event_title_and_time(e) for e in events)
        return f"{len(events)} events — {titles}."
    messages = result.get("messages")
    if isinstance(messages, list):
        if not messages:
            # Explain what was searched rather than a bare "nothing found" —
            # the richer sender-diagnostic phrasing (email_flow.no_match_message)
            # lives in the single-provider deep-read path; this "both
            # providers, no cue" merge only has the compiled query string here.
            query = (result.get("query") or "").strip()
            if query and query != "in:inbox":
                return f'no emails matched "{query}".'
            return "no matching emails."
        if len(messages) == 1:
            m = messages[0]
            return f"{m.get('subject') or '(no subject)'} from {m.get('from') or 'unknown'}."
        subjects = "; ".join(
            f"{m.get('subject') or '(no subject)'} from {m.get('from') or 'unknown'}" for m in messages
        )
        return f"{len(messages)} emails — {subjects}."
    return "checked, nothing notable to report."


def _run_both_providers(user, entry: dict, payload: dict) -> str:
    """Run a read twin against both connected providers with the same compiled
    payload, tagging each half of the merged reply by source."""
    parts = []
    for label, tool_name in (("Google", entry["google"]), ("Microsoft", entry["microsoft"])):
        try:
            result = tool_registry.run_read(user, tool_name, payload)
        except Exception:  # noqa: BLE001 - one provider failing must never break the other
            log.warning("collect: 'both' read failed for %s", tool_name, exc_info=True)
            parts.append(f"{label}: I couldn't check that right now.")
            continue
        parts.append(f"{label}: {_summarize_read(result)}")
    return " ".join(parts)


def current_time(config, tz_name: str | None = None) -> datetime:
    """Public wrapper around ``_now`` — the orchestrator needs "now" too."""
    return _now(config, tz_name)


def detect_tool_for_text(config, text: str, history: str | None = None) -> str | None:
    """Public wrapper around ``_detect_tool`` for the multi-task orchestrator,
    which classifies each extracted sub-task's own summary the same way a
    single-message turn is classified."""
    return _detect_tool(config, text, history=history)


def route_tool_for_provider(user, tool: str | None, text: str, preferred: str | None = None):
    """Public wrapper around ``_route_by_connection`` for the orchestrator.

    Keeps the orchestrator's original ``(tool, ask_provider)`` shape -- it has
    no "both" merge/resume support (that's chat-only, see the ``clarify_provider``
    handling in ``_collect_impl``), so a "both" cue is treated as ambiguous here,
    exactly as it was before "both" existed: unresolved -> ask. ``preferred`` is
    the conversation's established provider (if any) so a task doesn't re-ask when
    the user already picked one.
    """
    tool, ask_provider, provider = _route_by_connection(user, tool, text, preferred=preferred)
    return tool, ask_provider or provider == "both"


def extract_fields_for_task(config, schema, collected: dict, message: str,
                             history: str | None = None) -> dict:
    """Public wrapper around ``_extract`` for one orchestrator task: runs the
    same deterministic + LLM field extraction a single-message turn would, but
    against a sub-task's own summary text instead of the raw user message."""
    return _extract(config, schema, collected, [], message, current_time(config), history=history)


def resolve_by_title(user, tool: str, collected: dict, payload: dict, now: datetime) -> tuple[dict | None, str | None]:
    """Public wrapper: resolve a cancel/update-event or task-action tool's
    "title" into the concrete ``event_id``/``task_id`` the connector needs —
    the same resolution the single-message flow runs, reused here so an
    orchestrator task named by title (not by opaque id, which no one types in
    chat) doesn't just fail on a missing id.
    """
    if tool in _RESOLVE_TOOLS:
        outcome = _resolve_event_payload(user, tool, collected, payload, now, {})
        if outcome["status"] == event_resolution.RESOLVED:
            return {**payload, **outcome["event"]}, None
        if outcome["status"] == event_resolution.SELECTION:
            # An orchestrator task can't render selection cards; surface the
            # ambiguity as a resolve error so the task pauses with a clear reason.
            return None, outcome["selection"]["message"]
        return None, outcome["message"]  # NONE
    if tool in _TASK_RESOLVE_TOOLS:
        resolved, error = _resolve_task_payload(user, tool, collected, payload)
        if error:
            return None, error
        return (resolved or payload), None
    return payload, None


_GOOGLE_TASKS_CUES = (
    "my tasks", "my task", "google tasks", "google task",
    "task list", "todo list", "to-do list", "to do list",
    "list tasks", "list task", "show tasks", "show task",
    "create task", "add task", "complete task", "mark task",
)


def _is_google_tasks_specific(message: str) -> bool:
    low = (message or "").lower()
    # Any explicit mention of a "task" is a Tasks request -- honour it and let the
    # flow honestly report if Tasks isn't connected, rather than silently showing
    # the calendar instead ("were there any tasks?").
    if re.search(r"\btasks?\b", low):
        return True
    return any(cue in low for cue in _GOOGLE_TASKS_CUES)


def _fallback_tool_for_unconnected_tasks(user, tool: str | None, message: str) -> str | None:
    if tool not in ("tasks_list_tasks", "tasks_create_task"):
        return tool
    if pp.has_service(user, "tasks"):
        return tool
    if not pp.has_service(user, "calendar"):
        return tool
    if _is_google_tasks_specific(message):
        return tool
    return "calendar_list_events"


def _demote_meet(tool: str | None, message: str) -> str | None:
    """A plain "schedule a meeting" is a calendar event; only an actual Meet ask
    (a "meet", a video call, a meeting *with* people) needs a Meet link."""
    if tool == "meet_create_meeting" and not calendar_flow.is_meet_request(message):
        return "calendar_create_event"
    return tool


# Verbs that mark a contact WRITE within the Contacts domain.
_CONTACT_DELETE_RE = re.compile(r"\b(delete|remove|drop|erase|forget)\b", re.I)
_CONTACT_UPDATE_RE = re.compile(r"\b(update|change|edit|modify|correct|fix|set|rename)\b", re.I)
_CONTACT_CREATE_RE = re.compile(r"\b(create|save|new)\b", re.I)
_CONTACT_FIELD_RE = re.compile(r"\b(number|phone|mobile|cell|e-?mail|address)\b", re.I)
# Explicit search cues — these beat a list-phrasing read of the same sentence.
_CONTACT_SEARCH_CUE_RE = re.compile(r"\b(search|find|lookup|look\s*up)\b", re.I)
# List-the-book phrasing ("what contacts do I have", "show my contacts"). Checked
# BEFORE residual person-token extraction so a leftover filler/typo ("ahve" from
# a mangled "have") cannot flip a list ask into a named search.
_CONTACT_LIST_CUE_RE = re.compile(
    r"\b(list|show|display|all|my|what|which|who|how\s+many)\b",
    re.I,
)


def _is_contacts_list_request(message: str) -> bool:
    """True for a whole-address-book list ask (not a named search)."""
    low = message or ""
    if not domain_router._CONTACT_NOUN_RE.search(low):
        return False
    if _CONTACT_SEARCH_CUE_RE.search(low):
        return False
    return bool(_CONTACT_LIST_CUE_RE.search(low))


def _route_task_tool(message: str) -> str:
    """Exact Tasks tool for a message the domain router flagged as Tasks."""
    if intent_router.is_bulk_task_complete(message):
        return "tasks_complete_task"
    routed = intent_router.route(message, limit=5)
    for s in routed.get("suggestions", []):
        tool = s.get("tool")
        if tool and (tool.startswith("tasks_") or tool.startswith("microsoft_todo_")):
            return tool
    low = message or ""
    if re.search(r"\b(complete|finish|done|tick|mark)\b", low, re.I):
        return "tasks_complete_task"
    if re.search(r"\b(delete|remove)\b", low, re.I):
        return "tasks_delete_task"
    if re.search(r"\b(update|edit|rename|change)\b", low, re.I):
        return "tasks_update_task"
    if re.search(r"\b(add|create|new|make|start)\b", low, re.I):
        return "tasks_create_task"
    return "tasks_list_tasks"


def _route_contact_tool(message: str) -> str:
    """The exact Contacts tool for a message the domain router flagged as
    Contacts: delete / update / create / search / list. Never routes outside the
    Contacts domain (the point of the domain-priority router)."""
    low = message or ""
    if _CONTACT_DELETE_RE.search(low):
        return "contacts_delete_contact"
    if _CONTACT_UPDATE_RE.search(low) or (re.search(r"\badd\b", low) and _CONTACT_FIELD_RE.search(low)):
        return "contacts_update_contact"
    if _CONTACT_CREATE_RE.search(low) or (
        re.search(r"\badd\b", low) and domain_router._CONTACT_NOUN_RE.search(low)
    ):
        return "contacts_create_contact"
    # Explicit search verbs → search tool (even with no name yet — slot-fill asks).
    if _CONTACT_SEARCH_CUE_RE.search(low):
        return "contacts_search_contacts"
    # List phrasing wins over residual token extraction (Bug: "what contacts do
    # I have" misread as a named search for leftover filler).
    if _is_contacts_list_request(message):
        return "contacts_list_contacts"
    # A named target -> search that person; otherwise list the whole book.
    # Reverse phone asks ("whose number is this?") without digits go to search
    # so the ask/pending handler can prompt — never dump the whole address book.
    if _is_reverse_phone_ask(message):
        return "contacts_search_contacts"
    if domain_router._BARE_PHONE_RE.match(message or ""):
        return "contacts_search_contacts"
    return "contacts_search_contacts" if slot_filler.extract_person_query(message) else "contacts_list_contacts"


def _route_email_tool(message: str) -> str:
    """The exact Email tool for a message the domain router flagged as Email.
    Reuses the (well-tested) keyword rules in ``intent_router`` for send vs
    unread vs search so email tool selection is unchanged; only the DOMAIN
    decision (email beats calendar) is new."""
    routed = intent_router.route(message, limit=5)
    for s in routed.get("suggestions", []):
        tool = s.get("tool")
        if tool and (tool.startswith("gmail_") or tool.startswith("outlook_mail_")):
            if tool in ("gmail_list_unread", "outlook_mail_list_unread") \
                    and gmail_query.has_filters_beyond_unread(message):
                return "gmail_search_messages" if tool == "gmail_list_unread" else "outlook_mail_search_messages"
            return tool
    # Mail-as-verb ("email Bob …") with no keyword-rule hit is a send.
    if domain_router._LEADING_MAIL_VERB_RE.match(low := (message or "")) and low:
        return "gmail_send_message"
    return "gmail_search_messages"


def _detect_tool(config, message: str, history: str | None = None,
                  now: datetime | None = None, skip_knowledge: bool = False,
                  trace: pipeline_trace.PipelineTrace | None = None,
                  calendar_context: dict | None = None) -> str | None:
    """Pick the tool (or intent) for a brand-new request.

    Ranked intent planning runs first (ambiguous bare inventory asks clarify
    instead of apologising). Domain-priority Contacts/Email then beat knowledge
    and overview. Calendar rules, the keyword router, then the LLM follow.

    ``skip_knowledge`` bypasses the knowledge-base sentinel so a recall query that
    the knowledge base couldn't answer can be re-detected against live connectors
    (e.g. "emails from Taj" falls back to a live Gmail search) instead of dead-
    ending on an empty knowledge answer.
    """
    plan = intent_plan.rank(message)
    if trace is not None:
        trace.set(intent_candidates=intent_plan.as_debug(plan),
                  selected_intent=(plan.selected.name if plan.selected else None))
    if plan.clarify:
        log.info("detect_tool: clarify_domain text=%r", (message or "")[:160])
        return intent_plan.CLARIFY_DOMAIN

    # "did you send it?" / "did you invite Jagan?" / "is it done?" re-checks the
    # LIVE calendar for the last event we touched — checked BEFORE the calendar
    # classifier so "did you create the meeting" isn't mis-routed to a NEW create.
    if status_verification.is_status_check(message):
        return "status_check"

    # A question about whether an account/integration is CONNECTED ("Do I have
    # Teams calendar?", "is my Outlook connected?") is not a request for calendar
    # or email DATA — answer it from the live connection state, never by showing
    # the calendar. Checked BEFORE the calendar classifier, whose broad "…
    # calendar" match would otherwise hijack it. The reasoning layer only returns
    # "connection" for genuine connection questions (a data/time cue always wins),
    # so this never steals "what's on my calendar today". "capability" ("what can
    # you do") is deliberately left to the existing smalltalk fallback.
    if reasoning.classify_inquiry(config, message, history=history) == "connection":
        return "connection_status"

    # Domain priority: Tasks beat Contacts (so "add a new task" never becomes a
    # people lookup). Contacts / Email beat knowledge + daily-overview.
    # Bulk follow-ups ("mark everything as done" / "mark all as read") are
    # claimed here (before LLM) so a prior list/count turn cannot be re-run.
    bulk = intent_router.classify_bulk_followup(message)
    if bulk == "task_complete":
        tool = "tasks_complete_task"
        log.info("detect_tool: bulk_task_complete tool=%s text=%r", tool, (message or "")[:160])
        return tool
    if bulk == "mail_mutate" or (
        intent_router.is_bulk_mail_ambiguous(message) and _history_suggests_mail(history)
    ):
        log.info("detect_tool: bulk_mail_unsupported text=%r", (message or "")[:160])
        return "mail_bulk_unsupported"

    domain = domain_router.classify(message)
    if domain == domain_router.TASKS:
        tool = _route_task_tool(message)
        log.info("detect_tool: domain=tasks tool=%s text=%r", tool, (message or "")[:160])
        return tool
    if domain == domain_router.CONTACTS:
        tool = _route_contact_tool(message)
        log.info(
            "detect_tool: domain=contacts tool=%s text=%r",
            tool, (message or "")[:160],
        )
        return tool
    if domain == domain_router.EMAIL:
        tool = _route_email_tool(message)
        log.info(
            "detect_tool: domain=email tool=%s text=%r",
            tool, (message or "")[:160],
        )
        return tool

    # Recall/aggregate questions ("what did Sarah ask me yesterday?", "everything
    # about John") are answered from the knowledge base when no Contacts/Email
    # domain claimed the message. Gated on KNOWLEDGE_SYNC_ENABLED.
    knowledge_enabled = bool(config.get("KNOWLEDGE_SYNC_ENABLED"))
    if knowledge_enabled and not skip_knowledge and intent_router.knowledge_query_match(message):
        return "knowledge_query"

    # A broad daily-overview question ("what do I have today") merges calendar
    # events AND tasks — only when Contacts/Email did not already claim it.
    if daily_overview.is_overview_request(message):
        return "daily_overview"

    # Reminder vs active object (task/event) — before calendar classify defaults
    # every "set reminder" / "remainder" to a brand-new calendar event.
    rem = reminder_resolution.resolve(message, calendar_context)
    if rem:
        return rem

    # Destination-aware travel ("I'm going to Kempegowda Airport", "headed to
    # Infosys") must beat casual calendar scheduling that also matches
    # "I'm going to … <activity>".
    if destination_travel.extract_destination_phrase(message):
        for s in (intent_router.route(message, limit=5).get("suggestions") or []):
            if s.get("tool") == "travel_plan_trip":
                log.info("detect_tool: destination_travel tool=travel_plan_trip text=%r",
                         (message or "")[:160])
                return "travel_plan_trip"

    cal_tool = calendar_flow.classify_calendar_intent(message)
    if cal_tool:
        return _demote_meet(cal_tool, message)

    routed = intent_router.route(message)
    tool = routed["suggestions"][0]["tool"] if routed.get("suggestions") else None
    tool = _demote_meet(tool, message)

    if llm_extractor.is_enabled(config):
        llm = llm_extractor.route(config, message, tool_registry.catalog(), history=history, now=now)
        # The LLM may also route a recall question to the knowledge base via the
        # `knowledge_query` sentinel (not a registry tool, so accept it before the
        # get_spec guard that would otherwise drop it) — same feature gate.
        if knowledge_enabled and llm and llm.get("tool") == "knowledge_query":
            return "knowledge_query"
        if llm and llm.get("tool") and tool_registry.get_spec(llm["tool"]):
            llm_tool = llm["tool"]
            # Task noun / plate-table idiom beats calendar day bias in history —
            # never let the LLM demote an explicit tasks ask to list_events.
            if (
                tool
                and str(tool).startswith(("tasks_", "microsoft_todo_"))
                and str(llm_tool).startswith(("calendar_", "outlook_calendar_", "meet_"))
                and (
                    domain_router.is_tasks(message)
                    or re.search(
                        r"\b(?:tasks?|to-?dos?)\b|\bon\s+(?:my|the)\s+(?:table|plate)\b",
                        message or "",
                        re.I,
                    )
                )
            ):
                log.info(
                    "detect_tool: keep_tasks_over_llm_calendar keyword=%s llm=%s text=%r",
                    tool, llm_tool, (message or "")[:160],
                )
            else:
                tool = llm_tool

    override = calendar_flow.classify_calendar_intent(message)
    if override:
        return _demote_meet(override, message)

    # "unread emails from Taj" / "unread from yesterday" routes to the bare
    # unread-list tool on the "unread" keyword alone, which would silently drop
    # the sender/date. Promote to a full search so every filter survives (the
    # compiled query still carries is:unread — see build_gmail_query).
    if tool in ("gmail_list_unread", "outlook_mail_list_unread") and gmail_query.has_filters_beyond_unread(message):
        return "gmail_search_messages" if tool == "gmail_list_unread" else "outlook_mail_search_messages"

    # Weather: temporal cue beats keyword/LLM default (e.g. "later today" must
    # not stay on bare 5-day forecast or current-only).
    if tool in _WEATHER_TOOLS:
        remapped = location_mod.weather_tool_for(message)
        if remapped:
            tool = remapped

    return tool


def _answer_from_knowledge(config, user, conversation_id, message, on_chunk):
    """Answer a recall question from the cross-app knowledge base. Returns
    ``(answer_or_None, debug)``. Also fires a best-effort background re-sync of
    any stale sources so the next answer is fresher (the answer itself is served
    immediately from the KB — never blocked on a live fetch)."""
    if on_chunk is not None:
        answer, debug = knowledge_reply.stream_reply(config, user, conversation_id, message, on_chunk)
    else:
        answer, debug = knowledge_reply.reply(config, user, conversation_id, message)
    if answer:
        try:
            stale = freshness_service.stale_sources(config, user)
            if stale:
                freshness_service.trigger_resync(user, stale)
        except Exception:  # noqa: BLE001 — freshness is best-effort
            pass
    return answer, debug


def _seed_from_router(message: str, tool: str, schema: intent_schemas.IntentSchema) -> dict:
    routed = intent_router.route(message)
    # The router only emits Google tool names; when `tool` is a Microsoft twin,
    # also match its Google counterpart so router-extracted params (e.g. a task
    # title) still seed the twin's schema. Values are provider-agnostic.
    entry = _TWIN_BY_TOOL.get(tool)
    candidates = {tool, entry["google"]} if entry else {tool}
    params = next(
        (s.get("params") or {} for s in routed.get("suggestions", []) if s.get("tool") in candidates),
        {},
    )
    names = {f.name for f in schema.fields}
    return {k: v for k, v in params.items() if k in names and v not in (None, "", [], {})}


def _coerce(schema: intent_schemas.IntentSchema, name: str, value, now) -> object | None:
    field = schema.field(name)
    input_type = field.input_type if field else "text"
    if name in ("startDate", "endDate"):
        return slot_filler.resolve_date(value, now)
    if name in ("startTime", "endTime"):
        return slot_filler.parse_time(str(value))
    if name == "duration":
        if isinstance(value, (int, float)):
            return int(value) or None
        return slot_filler.parse_duration(str(value))
    if name in ("recurrenceInterval", "recurrenceCount", "recurrenceDayOfMonth", "recurrenceSetpos"):
        try:
            return int(value)
        except (TypeError, ValueError):
            return None
    if name == "recurrenceEndDate":
        return slot_filler.resolve_date(value, now)
    if name == "reminderMinutes":
        text = str(value).strip().lower()
        if text in ("none", "off", "no", "no reminder"):
            return 0
        try:
            return int(value)
        except (TypeError, ValueError):
            return None
    if input_type == "email_list":
        if isinstance(value, str):
            return slot_filler.find_emails(value) or [value] if "@" in value else None
        return [str(v) for v in value] if isinstance(value, list) else None
    if input_type == "place_list":
        if isinstance(value, list):
            items = [str(v).strip() for v in value if str(v).strip()]
        elif isinstance(value, str):
            # "A, then B and C via D" -> ["A","B","C","D"]
            items = [p.strip() for p in re.split(r"\s*(?:,|;|\bthen\b|\band\b|\bvia\b)\s*", value) if p.strip()]
        else:
            items = []
        return items or None
    if input_type == "bool":
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in ("true", "yes", "1", "on")
    return value


def _context_start_hour(calendar_context: dict | None) -> int | None:
    """Start hour (0–23) of the conversation's active event, if known."""
    ev = event_resolution.single_referenced_event(calendar_context or {})
    if not isinstance(ev, dict):
        return None
    start = ev.get("start") or {}
    raw = start.get("dateTime") if isinstance(start, dict) else None
    raw = raw or ev.get("start_time") or ev.get("startTime")
    if not raw:
        return None
    try:
        # "2026-07-22T18:00:00+05:30" or "18:00"
        if "T" in str(raw):
            return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).hour
        if re.match(r"^\d{1,2}:\d{2}", str(raw)):
            return int(str(raw).split(":")[0])
    except (TypeError, ValueError):
        return None
    return None


def _extract(config, schema, collected, asked, message, now, history: str | None = None,
             calendar_context: dict | None = None) -> dict:
    if schema.extractor == "calendar":
        updates = dict(slot_filler.extract_calendar(message, collected, asked, now))
    elif schema.extractor == "reminder":
        updates = dict(slot_filler.extract_reminder(message, collected, asked, now))
    elif schema.extractor == "calendar_list":
        updates = dict(slot_filler.extract_event_query(message, collected, now))
    elif schema.extractor == "calendar_free":
        updates = dict(slot_filler.extract_calendar_free(message, collected, now))
    elif schema.extractor == "cancel_event":
        updates = dict(slot_filler.extract_cancel_event(message, collected, asked, now))
    elif schema.extractor == "update_event":
        updates = dict(slot_filler.extract_update_event(
            message, collected, asked, now,
            context_hour=_context_start_hour(calendar_context),
        ))
    elif schema.extractor == "contact":
        updates = dict(slot_filler.extract_contact_create(message, collected, asked))
    elif schema.extractor == "none":
        updates = {}
    else:
        updates = dict(slot_filler.extract_generic(message, schema.public_fields(), collected, asked))

    llm = llm_extractor.extract_fields(
        config, schema.intent, schema.public_fields(), collected, asked, message,
        history=history, now=now,
    )
    if llm:
        for name, value in llm.items():
            coerced = _coerce(schema, name, value, now)
            if coerced not in (None, "", [], {}):
                updates[name] = coerced
    # The LLM extractor free-forms field values from prose and has no schema
    # awareness of what a place looks like -- it can hallucinate a relative-time
    # phrase ("tomorrow in the same time") into "location". Sanitize the same
    # way the rule router already does, so a bad extraction leaves the field
    # missing (re-asked) instead of reaching the geocoder as a bogus place name.
    if schema.field("location") is not None and "location" in updates:
        cleaned = location_mod.clean_place_text(updates["location"])
        if cleaned:
            updates["location"] = cleaned
        else:
            updates.pop("location", None)
    return updates


def _merge(collected: dict, updates: dict) -> dict:
    out = dict(collected or {})
    for k, v in (updates or {}).items():
        if v not in (None, "", [], {}):
            out[k] = v
    return out


def _build_state(intent: str, collected: dict, asked: list, calendar_context: dict) -> dict:
    return calendar_flow.state_with_calendar_context(intent, collected, asked, calendar_context)


_CANCEL_TOOLS = ("calendar_cancel_event", "outlook_calendar_cancel_event")
_RESOLVE_TOOLS = _CANCEL_TOOLS + ("calendar_update_event", "outlook_calendar_update_event")

# Tools that invite attendees -- a bare name typed for any of these needs
# resolving to a real email (see attendee_resolution.py) before it's ever
# treated as a literal address. Includes the update tools so "add <name> to that
# meeting" resolves the person and then patches the existing event (the resolved
# event id is pinned into `collected` before the confirm micro-turn so the pick
# reply lands on the right event -- see the attendee-hint block below).
_ATTENDEE_HINT_TOOLS = (
    "calendar_create_event", "meet_create_meeting",
    "outlook_calendar_create_event", "outlook_calendar_create_meeting",
    "calendar_update_event", "outlook_calendar_update_event",
)

# Create tools that carry attendees -- a blank title on these can be inferred
# from the guest list ("Meeting with Rizwan"); an UPDATE is excluded so it keeps
# the existing event's title.
_CREATE_ATTENDEE_TOOLS = (
    "calendar_create_event", "meet_create_meeting",
    "outlook_calendar_create_event", "outlook_calendar_create_meeting",
)

# Create-family tools/intents that must keep collected slots across a mid-turn
# reclassify (create_reminder shares calendar_create_event; meet ↔ event).
_CREATE_FAMILY_TOOLS = frozenset({
    "calendar_create_event", "meet_create_meeting",
    "outlook_calendar_create_event", "outlook_calendar_create_meeting",
})
_CREATE_FAMILY_INTENTS = frozenset({
    "create_calendar_event", "create_meeting", "create_reminder",
    "create_calendar_event_outlook", "create_meeting_outlook",
})


def _parse_reminder_offset_minutes(message: str) -> int | None:
    """Optional popup offset from phrases like 'remind me 15 minutes before'."""
    text = message or ""
    m = re.search(
        r"(\d{1,3})\s*(?:min(?:ute)?s?)\s*(?:before)?|"
        r"(?:remind(?:\s+me)?|reminder)\s+(?:me\s+)?(\d{1,3})\s*(?:min(?:ute)?s?)",
        text, re.I,
    )
    if m:
        return int(m.group(1) or m.group(2))
    if re.search(r"\b(?:an?\s+)?hour\s+before\b", text, re.I):
        return 60
    if re.search(r"\b(?:half\s+an?\s+hour|30\s*min)\s+before\b", text, re.I):
        return 30
    return None


def _is_create_family_continuation(current_schema, switch_name: str | None) -> bool:
    """True when a mid-collection reclassify must KEEP slots, not wipe them.

    ``create_reminder`` is an *intent* that shares ``calendar_create_event`` —
    comparing the raw string to ``schema.tool`` falsely treated it as a switch
    and replaced ``collected`` with ``{}`` (the forgotten-title/time bug).
    """
    if not current_schema or not switch_name:
        return False
    if current_schema.tool not in _CREATE_FAMILY_TOOLS and current_schema.intent not in _CREATE_FAMILY_INTENTS:
        return False
    if switch_name == "create_reminder":
        return True
    new_schema = intent_schemas.resolve(switch_name)
    if new_schema is None:
        return False
    if new_schema.tool == current_schema.tool:
        return True
    if (
        new_schema.tool in _CREATE_FAMILY_TOOLS
        and current_schema.tool in _CREATE_FAMILY_TOOLS
    ):
        return True
    if new_schema.intent in _CREATE_FAMILY_INTENTS:
        return True
    return False


def _apply_create_family_continuation(schema, collected: dict, switch_name: str, message: str):
    """Keep slots; optionally adopt meet schema or attach reminderMinutes."""
    new_schema = intent_schemas.resolve(switch_name) if switch_name else None
    if switch_name == "create_reminder" or (new_schema and new_schema.intent == "create_reminder"):
        mins = _parse_reminder_offset_minutes(message)
        if mins is not None:
            collected["reminderMinutes"] = mins
        elif "reminderMinutes" not in collected:
            # Bare "add a reminder" mid-create → default 30 minutes before.
            collected["reminderMinutes"] = 30
        return schema, collected
    if new_schema is not None and new_schema.tool != schema.tool and new_schema.tool in _CREATE_FAMILY_TOOLS:
        # meet ↔ event: switch schema, preserve every collected slot.
        return new_schema, dict(collected)
    if new_schema is not None and new_schema.tool == schema.tool:
        return new_schema, dict(collected)
    return schema, collected


def _try_attach_reminder_to_active_event(message: str, calendar_context: dict | None,
                                         preferred_tool: str | None = None):
    """Bind a bare 'set a reminder' to the active event via update + reminderMinutes.

    Returns ``(schema, collected, asked)`` or ``None`` when this should stay a
    fresh ``create_reminder`` (new subject, or no referenced event).
    """
    if reminder_resolution.has_new_reminder_subject(message):
        return None
    event = event_resolution.single_referenced_event(calendar_context or {})
    if not isinstance(event, dict) or not event.get("id"):
        return None
    mins = _parse_reminder_offset_minutes(message)
    if mins is None:
        mins = 30
    provider = str(event.get("provider") or "").lower()
    if preferred_tool and str(preferred_tool).startswith("outlook_"):
        tool = "outlook_calendar_update_event"
    elif provider in ("microsoft", "outlook"):
        tool = "outlook_calendar_update_event"
    else:
        tool = "calendar_update_event"
    schema = intent_schemas.for_tool(tool)
    if schema is None:
        return None
    collected = {
        "event_id": event["id"],
        "calendar_id": event.get("calendar_id") or "primary",
        "reminderMinutes": mins,
    }
    summary = event.get("summary") or event.get("title")
    if summary:
        collected["title"] = summary
    log.info(
        "[Orchestrator] attach reminderMinutes=%s to event_id=%s",
        mins, event.get("id"),
    )
    return schema, collected, []

# Calendar write tools whose collected date/time must pass the past/duration
# sanity checks before we compile a payload (create/meet/reminder share the
# create tool; update can also move an event into the past or invert its times).
_TIME_VALIDATED_TOOLS = (
    "calendar_create_event", "meet_create_meeting", "calendar_update_event",
    "outlook_calendar_create_event", "outlook_calendar_create_meeting",
    "outlook_calendar_update_event",
)

# NEW events only (not update/cancel): the proactive conflict check looks at
# what's already on the calendar and asks before creating something that
# overlaps, is back-to-back, looks like a duplicate, or lands at an unusual
# hour. Scoped to creates for now -- an update that only renames or reassigns
# attendees (no time change) shouldn't get re-litigated against the calendar
# every time, and a moved event would need to exclude itself from its own
# conflict check, which is a separate piece of work.
_CONFLICT_CHECKED_TOOLS = (
    "calendar_create_event", "meet_create_meeting",
    "outlook_calendar_create_event", "outlook_calendar_create_meeting",
)


def _provider_for_tool(tool: str) -> str:
    return "microsoft" if (tool or "").startswith("outlook_") else "google"


# --- recurring-delete scope --------------------------------------------------

_DELETE_SCOPE_OPTIONS = [
    {"id": "instance", "label": "Just this event"},
    {"id": "following", "label": "This and all following events"},
    {"id": "series", "label": "The entire series"},
]


def _delete_scope_prompt(title: str | None) -> str:
    name = f'"{title}"' if title else "That event"
    return (
        f"{name} is a recurring event. Would you like me to delete:\n"
        "• Just this event\n"
        "• This and all following events\n"
        "• The entire series"
    )


# --- person memory -----------------------------------------------------------

# Pronouns that point back at the last person resolved this conversation
# ("invite him too", "add her"). Kept narrow so an ordinary word never triggers.
_PERSON_PRONOUN_RE = re.compile(r"\b(him|her|them|that person)\b", re.I)


def _looks_like_person_name(text: str | None) -> bool:
    """A cheap guard so only a plausible NAME is re-searched as a corrected
    attendee. A correction the reasoning layer extracted ("I said Jagan" ->
    "Jagan") should trigger a fresh contact search; a time/number/email a
    mis-classified reply produced ("no, 3 PM", "5") must NOT be searched as a
    person. Rejects anything carrying an "@" or a digit, or more than four
    words, and requires at least one letter."""
    t = (text or "").strip()
    if not t or "@" in t or any(ch.isdigit() for ch in t):
        return False
    if len(t.split()) > 4:
        return False
    return bool(re.search(r"[A-Za-z]", t))


# --- follow-up event modification (stateful create-vs-update decision) -------
# A recent event in conversation memory turns bare "add/invite/remove <name>"
# into an UPDATE of that event, not a new create. The stateless calendar
# classifier can't know an event exists, so this runs in the orchestrator where
# calendar_context is available. Verb-anchored + name-shaped so a genuine new
# create ("schedule a meeting with Bob tomorrow") is never swallowed.
_FOLLOWUP_ADD_RE = re.compile(r"^\s*(?:also\s+|and\s+)?(?:add|invite|include)\s+(.+)$", re.I)
_FOLLOWUP_REMOVE_RE = re.compile(
    r"^\s*(?:remove|uninvite|drop|kick(?:\s+out)?|take\s+off|take\s+out)\s+(.+)$", re.I)
# Scaffolding that marks a genuinely NEW event, so a recent event doesn't turn a
# fresh create into an update ("add a meeting tomorrow", "invite Bob to a new call").
_NEW_EVENT_SCAFFOLD_RE = re.compile(
    r"\b(?:a|an|another|new)\s+(?:meeting|event|appointment|call|sync|reminder|"
    r"catch[\s-]?up|1:1|one[\s-]on[\s-]one)\b", re.I)
# A trailing prepositional/reference clause ("... in that", "... to the meeting",
# "... from the event"), stripped so the person is "Jagan", not "Jagan in that".
# Triggered by a preposition OR a bare reference word — a following event noun is
# NOT required (the original bug: "in that" survived because no noun followed).
_TRAILING_REF_CLAUSE_RE = re.compile(
    r"\s+(?:in|into|to|from|on|for|at)\b.*$"
    r"|\s+(?:that|this|it|the)\b.*$",
    re.I,
)
# Conversational filler that is never part of a contact name — stripped as
# standalone tokens so only the person name is searched.
_PERSON_FILLER_TOKENS = frozenset({
    "add", "remove", "invite", "invited", "include", "drop", "uninvite", "take",
    "off", "out", "in", "into", "to", "from", "on", "for", "at", "that", "this",
    "it", "the", "a", "an", "and", "event", "events", "meeting", "meetings",
    "appointment", "appointments", "call", "calls", "calendar", "please", "kindly",
})


def _clean_person_hint(raw: str) -> str:
    """Reduce a spoken phrase to just the contact NAME to search with.

    Strips a trailing prepositional/reference clause ("in that", "to the meeting")
    and drops standalone conversational filler, so "add rizwan in that" -> "rizwan",
    "invite shruthi to the meeting" -> "shruthi", "remove nidhi from the meeting"
    -> "nidhi". A real email address is preserved verbatim (it isn't filler)."""
    text = (raw or "").strip()
    if not text:
        return ""
    if slot_filler.is_email(text):
        return text
    text = _TRAILING_REF_CLAUSE_RE.sub("", text).strip(" ,.!?")
    kept = [t for t in re.split(r"\s+", text)
            if t and t.lower().strip(".,!?") not in _PERSON_FILLER_TOKENS]
    return " ".join(kept).strip(" ,.!?")


def _follow_up_calendar_intent(message: str, calendar_context: dict) -> dict | None:
    """When a recent event is in conversation memory, classify a bare follow-up
    modification of it. Returns ``{"tool", "op": "add"|"remove", "name", "email"}``
    or ``None`` (no recent event, or not a follow-up modification — let normal
    routing decide). Never fabricates an email; ``email`` is only set when the
    user typed a literal address.

    Only attendee ADD/REMOVE are classified here — move/change/cancel already
    classify correctly from the message alone (they carry their own verbs/cues),
    so they need no event-context help.
    """
    ref = event_resolution.single_referenced_event(calendar_context)
    if not ref:
        return None
    text = (message or "").strip()
    if not text or _NEW_EVENT_SCAFFOLD_RE.search(text):
        return None  # a genuinely new event, or nothing to modify

    m_add = _FOLLOWUP_ADD_RE.match(text)
    m_remove = _FOLLOWUP_REMOVE_RE.match(text)
    if not m_add and not m_remove:
        return None

    # Route back to the SAME provider the event lives on (never guess): the
    # remembered event carries its provider, so an Outlook event updates via the
    # Outlook twin, a Google event via the Google tool.
    tool = ("outlook_calendar_update_event"
            if ref.get("provider") == "microsoft" else "calendar_update_event")
    op = "add" if m_add else "remove"
    raw = (m_add or m_remove).group(1)
    emails = slot_filler.find_emails(text)
    if emails:
        return {"tool": tool, "op": op, "name": None, "email": emails[0]}
    # A person name must remain after cleaning. "remove nidhi from the meeting"
    # -> "nidhi" (attendee removal); "remove the meeting"/"remove it" -> ""
    # (nothing name-like), so we defer to the cancel classifier instead of
    # mis-reading it as an attendee removal.
    name = _clean_person_hint(raw)
    if not _looks_like_person_name(name):
        return None
    return {"tool": tool, "op": op, "name": name, "email": None}


# --- read-only event questions (must never invoke an update) -----------------
# "What did you update/change/add/remove?", "what changed", "show me the changes",
# "explain what you modified" — answered from the remembered before/after snapshot.
_CHANGE_QUERY_RE = re.compile(
    r"\bwhat\b[^?]*\b(?:chang|updat|modif)"
    r"|\bwhat did you\b[^?]*\b(?:chang|updat|modif|edit|add|remov|do)"
    r"|\b(?:show|tell|explain|list)\b[^?]*\b(?:chang|updat|modif)"
    r"|\bthe changes?\b",
    re.I,
)
# "Show me the event / details", "what are the (updated) timings/time", "see the
# timings of the event" — a read of THE referenced event. Requires a referential
# qualifier (the/that/this/its/updated/event/meeting) before the detail noun so a
# broad "what's on my schedule today" listing is NOT captured here.
_DETAIL_QUERY_RE = re.compile(
    r"\b(?:show|see|view|tell\s+me|display|give\s+me|what(?:'?s| is| are| were)?)\b"
    r"[^?]*\b(?:the|that|this|its|updated|event|meeting)\b"
    r"[^?]*\b(?:event|meeting|appointment|timing|timings|time|details?|start|end)\b",
    re.I,
)


def is_change_query(message: str) -> bool:
    return bool(_CHANGE_QUERY_RE.search(message or ""))


def is_event_detail_query(message: str) -> bool:
    return bool(_DETAIL_QUERY_RE.search(message or ""))


def _read_event_details(user, calendar_context: dict) -> str | None:
    """The current details of the event the conversation refers to — live-refetched
    so the times/roster are authoritative, formatted via action_summary. ``None``
    when there is no event to read."""
    ev = event_resolution.single_referenced_event(calendar_context)
    if not ev:
        return None
    provider = ev.get("provider")
    connector_key = "outlook_calendar" if provider == "microsoft" else "calendar"
    get_tool = "outlook_calendar_get_event" if provider == "microsoft" else "calendar_get_event"
    live = None
    if pp.has_service(user, connector_key):
        try:
            live = tool_registry.run_read(
                user, get_tool,
                {"event_id": ev.get("id"), "calendar_id": ev.get("calendar_id") or "primary"})
        except Exception:  # noqa: BLE001 — fall back to the remembered snapshot
            live = None
    details = action_summary.format_event_details(live if (live and live.get("id")) else ev)
    return details or None


def _roster_emails(event: dict | None) -> list[str]:
    """The lowercased attendee emails on a remembered/fetched event, from either
    normalized shape ({"email"} or Graph {"emailAddress":{"address"}} or a bare
    string)."""
    out: list[str] = []
    for a in (event or {}).get("attendees") or []:
        if isinstance(a, dict):
            email = a.get("email") or (a.get("emailAddress") or {}).get("address")
        else:
            email = a
        if email:
            out.append(str(email).strip().lower())
    return out


def _live_event_roster(user, ref: dict) -> list[str]:
    """A live read of the event's current attendee emails, used when the
    remembered roster is empty (event created outside this session). Best-effort;
    returns [] on any failure so removal falls back to the remembered roster."""
    provider = ref.get("provider")
    connector_key = "outlook_calendar" if provider == "microsoft" else "calendar"
    if not pp.has_service(user, connector_key) or not ref.get("id"):
        return []
    try:
        if provider == "microsoft":
            from app.integrations.microsoft import registry as ms_registry
            conn = ms_registry.get_connector("outlook_calendar", user)
        else:
            from app.integrations.google import registry as google_registry
            conn = google_registry.get_connector("calendar", user)
        res = conn.execute_read_action(
            "get_event", {"event_id": ref.get("id"), "calendar_id": ref.get("calendar_id")})
    except Exception:  # noqa: BLE001 — a live roster read is best-effort
        return []
    return _roster_emails(res)


def _resolve_removal_targets(hints, roster: list[str]) -> tuple[list[str], list[str]]:
    """Map removal hints (a name or a literal email) onto emails ACTUALLY on the
    event's roster — never contacts, so we can only remove someone who is really
    invited. Returns (matched_emails, unresolved_hints). A name matches a roster
    address by its local-part (exact token or substring), so "nidhi" removes
    "nidhi@x.com"."""
    matched: list[str] = []
    unresolved: list[str] = []
    for h in hints:
        h = (h or "").strip()
        if not h:
            continue
        if slot_filler.is_email(h):
            (matched if h.lower() in roster else unresolved).append(h.lower())
            continue
        nh = h.casefold()
        hit = next(
            (e for e in roster
             if nh == e.split("@", 1)[0]
             or nh in re.split(r"[._+\-]+", e.split("@", 1)[0])
             or nh in e.split("@", 1)[0]),
            None,
        )
        (matched.append(hit) if hit else unresolved.append(h))
    return matched, unresolved


def _remember_person(calendar_context: dict, name: str | None, email: str | None) -> None:
    """Record the last person resolved (name + email) so a later pronoun
    reference ("invite him too") resolves without another contact search."""
    if email:
        calendar_context["last_person"] = {"name": name, "email": email}


def _remember_contact(calendar_context: dict | None, contact: dict | None) -> None:
    """Persist the active address-book contact for follow-up updates/deletes."""
    if not isinstance(calendar_context, dict) or not isinstance(contact, dict):
        return
    public = _contact_public(contact) if contact.get("name") or contact.get("email") else None
    if not public:
        return
    # Keep resource ids so a later write can target the same row.
    slim = dict(public)
    for key in ("resource_name", "contact_id", "service"):
        if contact.get(key):
            slim[key] = contact[key]
    calendar_context["last_contact"] = slim


def _active_contact_name(calendar_context: dict | None, message: str) -> str | None:
    """Name of the active contact when the user refers to them without re-naming.

    Handles "delete her", "update it", and bare CRUD that follows a single-result
    search. Returns ``None`` when there is no active contact or the message names
    someone else.
    """
    ctx = calendar_context if isinstance(calendar_context, dict) else {}
    active = ctx.get("last_contact")
    if not isinstance(active, dict):
        return None
    name = (active.get("name") or "").strip()
    if not name:
        return None
    low = (message or "").strip().lower()
    # Explicit other person in the message → do not override.
    named = slot_filler.extract_person_query(message, prefer_name=True)
    if named and named.casefold() not in name.casefold() and name.casefold() not in named.casefold():
        return None
    if named and (named.casefold() in name.casefold() or name.casefold() in named.casefold()):
        return name
    # Pronoun / bare "the contact" / update-delete without a new name.
    if re.search(r"\b(her|him|them|it|that contact|this contact|the contact)\b", low):
        return name
    if not named and re.search(r"\b(delete|remove|update|change|edit)\b", low):
        return name
    return None


def _attendee_name_map(calendar_context: dict) -> dict:
    """email -> display name for anyone resolved this conversation (the last
    confirmed person), so an inferred title reads as a name, not an address."""
    person = calendar_context.get("last_person")
    if isinstance(person, dict) and person.get("email") and person.get("name"):
        return {person["email"].lower(): person["name"]}
    return {}


def _infer_event_title(collected: dict, name_by_email: dict | None = None) -> str | None:
    """A sensible default title for a create that has attendees but no subject
    ("Meeting with Rizwan"), so a request that named people but no title doesn't
    stop to ask -- and never invents a title from generic request words (#4).
    Returns None when there are no attendees to name."""
    emails = [e for e in (collected.get("attendees") or []) if e]
    if not emails:
        return None
    names = []
    for e in emails:
        nm = (name_by_email or {}).get(e.lower())
        if not nm:
            nm = e.split("@", 1)[0].replace(".", " ").replace("_", " ").strip().title()
        names.append(nm)
    if len(names) == 1:
        who = names[0]
    elif len(names) == 2:
        who = f"{names[0]} and {names[1]}"
    else:
        who = ", ".join(names[:-1]) + f", and {names[-1]}"
    return f"Meeting with {who}"


def _queue_attendee_names(calendar_context: dict, names) -> None:
    """Stash attendee names that still need resolving so the write gate picks
    them up on a later turn (multi-guest "add Alice and Bob" where each needs a
    confirm/ask). Names are already stripped from ``collected['attendees']``."""
    names = [n for n in (names or []) if n]
    if names:
        queue = list(calendar_context.get("_attendee_name_queue") or [])
        queue.extend(names)
        calendar_context["_attendee_name_queue"] = queue


def _is_confident_single_match(hint: str, candidate: dict) -> bool:
    """True when a single resolved candidate is a HIGH-CONFIDENCE exact match for
    the hint — so it can be added without a confirm turn. Exact means: the hint
    equals the candidate's full display name, is a whole-word token of it (a
    first-name match like "Jagan" -> "Jagan Rao"), or equals the email local-part.
    A merely FUZZY or alias match ("Sruthi" ~ "Shruthi Maleyur", "Rizwan" as an
    alias of "Jagan Pon") is NOT confident and still confirms — inviting the wrong
    person to a real meeting is the costly mistake this guards against."""
    h = (hint or "").strip().casefold()
    if not h:
        return False
    name = (candidate.get("name") or "").strip().casefold()
    email = (candidate.get("email") or "").strip().casefold()
    local = email.split("@", 1)[0] if "@" in email else email
    if h == name or h == email or (local and h == local):
        return True
    return h in re.findall(r"[a-z0-9]+", name)


def _gate_write_attendees(user, schema, collected, calendar_context, asked, referenced):
    """Ensure every attendee on a calendar WRITE is a real email address.

    Any value that isn't itself an email — a bare name the LLM extractor or a
    prior answer left in ``collected['attendees']`` — is pulled out and resolved
    one at a time: a contact / mail-history hit asks the user to confirm; zero
    hits asks for the literal address (which also accepts another name). Only
    valid addresses are left on ``collected`` so a bare name can never reach the
    provider (which rejects it as an invalid attendee email — the original bug).

    Returns an ask-result dict when it needs the user, else ``None`` (the write
    proceeds with the addresses already validated)."""
    raw = list(collected.get("attendees") or [])
    emails = [a for a in raw if slot_filler.is_email(a)]
    inline_names = [a for a in raw if not slot_filler.is_email(a)]
    queued_names = list(calendar_context.pop("_attendee_name_queue", None) or [])
    names = queued_names + inline_names
    if not names:
        # Nothing to resolve. Leave `collected['attendees']` untouched -- creating
        # an empty list here would make a still-unanswered attendees field look
        # answered and skip the "who should I invite?" question.
        return None
    collected["attendees"] = emails  # bare names stripped; only addresses reach the connector

    # Normalize the hint to just the person name before searching, so a phrase
    # the extractor left ("rizwan in that") never reaches the resolver as a query
    # (which would over-match). An email hint is preserved verbatim.
    hint = _clean_person_hint(names[0]) or names[0]
    remaining = names[1:]
    common = {
        "intent": schema.intent, "hint": hint, "remaining_names": remaining,
        "event_id": collected.get("event_id"),
        "calendar_id": collected.get("calendar_id"),
        "title": collected.get("title"),
    }
    outcome = attendee_resolution.resolve_hint(user, hint)
    if outcome["status"] == attendee_resolution.NEEDS_CONFIRM:
        candidates = outcome["candidates"]
        # On a FOLLOW-UP update of an existing event ("add Jagan"), a single
        # high-confidence exact match is added without a confirm turn (requirement
        # #3 / the acceptance follow-ups). The FIRST add of a person on a fresh
        # create still confirms once (safety: a real invite to the wrong person is
        # costly), and any fuzzy/ambiguous match always confirms.
        _auto_ok = schema.tool in ("calendar_update_event", "outlook_calendar_update_event")
        if _auto_ok and len(candidates) == 1 and _is_confident_single_match(hint, candidates[0]):
            email = candidates[0]["email"]
            if email not in collected["attendees"]:
                collected["attendees"].append(email)
            collected["attendees_done"] = True
            _remember_person(calendar_context, candidates[0].get("name") or hint, email)
            if remaining:
                _queue_attendee_names(calendar_context, remaining)
                return _gate_write_attendees(
                    user, schema, collected, calendar_context, asked, referenced)
            return None
        prompt = attendee_resolution.build_prompt(hint, candidates)
        calendar_context["pending_attendee_confirm"] = {
            **common, "candidates": candidates, "prompt": prompt,
        }
        reply = "attendee_confirm"
    else:  # NEEDS_EMAIL — nobody matched, so ask for the address itself.
        prompt = attendee_resolution.build_email_prompt(hint)
        calendar_context["pending_attendee_email"] = {**common, "prompt": prompt}
        reply = "attendee_email"
    return {
        "matched": False, "reply": reply, "message": prompt,
        "state": _build_state(schema.intent, collected, list(asked), calendar_context),
        "referenced_attachment": referenced,
    }


def _recalled_person_email(calendar_context: dict, message: str) -> str | None:
    """The remembered person's email when the message refers to them by pronoun
    ("him"/"her"/"them"), else ``None``. Enables cross-turn "invite him too" for
    calendar invites — no email-write capability is involved."""
    person = calendar_context.get("last_person")
    if not isinstance(person, dict) or not person.get("email"):
        return None
    if _PERSON_PRONOUN_RE.search(message or ""):
        return person["email"]
    return None


def _interpret_delete_scope(message: str) -> str:
    """Map a reply to the recurring-delete prompt onto a scope.

    Returns "instance" | "following" | "series" | "cancel" | "unclear".
    Ordering matters: "this and following" must beat the bare "this" of the
    instance branch, and an explicit cancel beats everything.
    """
    low = (message or "").strip().lower()
    if not low:
        return "unclear"
    flat = low.replace("'", "")
    if low in ("1", "one", "first"):
        return "instance"
    if low in ("2", "two", "second"):
        return "following"
    if low in ("3", "three", "third"):
        return "series"
    if any(w in flat for w in ("never mind", "nevermind", "cancel", "stop", "leave it", "no thanks", "dont delete")):
        return "cancel"
    if any(w in flat for w in ("series", "entire", "whole series", "all events", "all of them",
                               "everything", "all occurrences", "all instances", "the whole thing")):
        return "series"
    if any(w in flat for w in ("following", "future", "onward", "onwards", "from now",
                               "and after", "rest of", "this and")):
        return "following"
    if any(w in flat for w in ("just this", "only this", "this one", "this event", "this occurrence",
                               "this instance", "single", "just today", "only today", "this")):
        return "instance"
    return "unclear"


# Intents whose action operates on an existing event, so a carried `event_id`
# (a tapped selection card) resumes the action directly instead of re-detecting.
_RESOLVE_INTENTS = {
    s.intent for s in (intent_schemas.for_tool(t) for t in _RESOLVE_TOOLS) if s
}


def _resolution_action(tool: str) -> str:
    """Coarse verb for the resolution engine's selection prompt."""
    return "cancel" if tool in _CANCEL_TOOLS else "update"


def _resolve_event_payload(
    user,
    tool: str,
    collected: dict,
    payload: dict,
    now: datetime,
    calendar_context: dict,
    message: str = "",
) -> dict:
    """Run the generic Event Resolution Engine for a mutating calendar action.

    Returns the engine's outcome dict (``status`` = resolved / selection / none).
    The engine records conversation memory into ``calendar_context`` in place, so
    the resolved (or searched) event is remembered for the next turn's "move it".
    """
    provider = "microsoft" if tool.startswith("outlook_calendar_") else "google"
    merged = {**collected, **payload}
    return event_resolution.resolve_event(
        user,
        action=_resolution_action(tool),
        collected=merged,
        now=now,
        calendar_context=calendar_context,
        provider=provider,
        message=message,
    )


# Task complete/update/delete need a task_id, but a user names the task by title
# ("mark buy milk done"). Resolve title -> id against the connected provider,
# mirroring calendar's resolve-by-title.
_TASK_CONNECTOR = {"google": "tasks", "microsoft": "microsoft_todo"}
_TASK_RESOLVE_TOOLS = (
    "tasks_complete_task", "tasks_update_task", "tasks_delete_task",
    "microsoft_todo_complete_task", "microsoft_todo_update_task", "microsoft_todo_delete_task",
)


def _pick_task(tasks: list[dict], title: str) -> dict | None:
    low = title.lower()
    exact = [t for t in tasks if (t.get("title") or "").lower() == low]
    if len(exact) == 1:
        return exact[0]
    partial = [t for t in tasks if low in (t.get("title") or "").lower()]
    if len(partial) == 1:
        return partial[0]
    return None


def _list_provider_tasks(user, provider: str) -> list[dict]:
    """Live incomplete tasks from the connected provider (empty on failure)."""
    try:
        if provider == "microsoft":
            from app.integrations.microsoft import registry as ms_registry
            conn = ms_registry.get_connector("microsoft_todo", user)
        else:
            from app.integrations.google import registry as google_registry
            conn = google_registry.get_connector("tasks", user)
        return list((conn.execute_read_action("list_tasks", {}) or {}).get("tasks") or [])
    except Exception:  # noqa: BLE001 — resolve falls through to a clear ask
        log.warning("collect: list tasks for resolve failed", exc_info=True)
        return []


def _has_prior_task_context(message: str, calendar_context: dict | None,
                            history: str | None = None) -> bool:
    """True when bulk-complete may bind to the active incomplete task set."""
    if re.search(r"\btasks?\b|\bto-?dos?\b", message or "", re.I):
        return True
    ctx = calendar_context or {}
    if ctx.get("last_incomplete_tasks") or ctx.get("last_created_task") or ctx.get("last_selected_task"):
        return True
    hist = history or ""
    if re.search(r"\b\d+\s+tasks?\b|\byou have\b.{0,40}\btasks?\b", hist, re.I):
        return True
    return False


_MAIL_HISTORY_RE = re.compile(
    r"\b(?:e-?mails?|mails?|inbox|unread|messages?)\b", re.I,
)

_MAIL_BULK_UNSUPPORTED_MSG = (
    "I can search and summarise your mail, but I can't mark messages as "
    "read, archive, or clear them from here."
)


def _history_suggests_mail(history: str | None) -> bool:
    """True when recent turns talked about inbox/unread mail."""
    return bool(history and _MAIL_HISTORY_RE.search(history))


def _should_refuse_bulk_mail(message: str, history: str | None = None,
                             conversation_id: str | None = None) -> bool:
    """True when a bulk mail write is asked but no mark-read/archive API exists.

    Explicit mark-all-read / archive-all-emails always refuse. Bare
    archive/clear/dismiss-all only when prior mail context is present — so we
    never steal a calendar/task clear, and never re-list the same unread set.
    """
    if intent_router.is_bulk_task_complete(message):
        return False
    if intent_router.is_bulk_mail_mutate(message):
        return True
    if not intent_router.is_bulk_mail_ambiguous(message):
        return False
    if _history_suggests_mail(history):
        return True
    return bool(_recall_email_context(conversation_id))


def _mail_bulk_unsupported_reply(referenced=None) -> dict:
    return {
        "matched": False,
        "reply": "mail_bulk_unsupported",
        "message": _MAIL_BULK_UNSUPPORTED_MSG,
        "referenced_attachment": referenced,
    }


def remember_incomplete_tasks(calendar_context: dict | None, tasks: list | None,
                              service: str = "tasks") -> dict:
    """Store the incomplete set from a list/count so bulk-complete can bind."""
    ctx = dict(calendar_context or {})
    rows = []
    for t in tasks or []:
        if not isinstance(t, dict) or not t.get("id"):
            continue
        status = (t.get("status") or "").lower()
        if status in ("completed", "complete"):
            continue
        rows.append({
            "id": t["id"],
            "title": t.get("title"),
            "task_list_id": t.get("task_list_id") or t.get("list_id") or "@default",
            "service": service,
        })
    if rows:
        ctx["last_incomplete_tasks"] = rows
    else:
        ctx.pop("last_incomplete_tasks", None)
    return ctx


def _resolve_task_by_title(user, provider: str, title: str) -> tuple[str | None, str | None]:
    """Return (task_id, error). Lists the provider's tasks and matches by title."""
    tasks = _list_provider_tasks(user, provider)
    match = _pick_task(tasks, title)
    if match:
        return match["id"], None
    if not tasks:
        return None, "You have no tasks to act on right now."
    names = ", ".join(f'"{t.get("title") or "Untitled"}"' for t in tasks[:4])
    suffix = "…" if len(tasks) > 4 else ""
    return None, f'I could not find a task matching "{title}". Your tasks: {names}{suffix}.'


def _resolve_task_payload(user, tool: str, collected: dict, payload: dict,
                          message: str = "", calendar_context: dict | None = None,
                          history: str | None = None):
    """Resolve payload's task by title -> task_id (or bulk task_ids). Returns (payload, error)."""
    provider = "microsoft" if tool.startswith("microsoft_todo_") else "google"
    if payload.get("task_id") and not collected.get("complete_all"):
        return payload, None

    bulk = (
        bool(collected.get("complete_all"))
        or intent_router.is_bulk_task_complete(message)
        or intent_router.is_bulk_task_title((collected.get("title") or "").strip())
    )
    if bulk and tool in ("tasks_complete_task", "microsoft_todo_complete_task"):
        if not _has_prior_task_context(message, calendar_context, history):
            return None, (
                "Which tasks should I mark done — all incomplete ones, or a specific task by name?"
            )
        remembered = (calendar_context or {}).get("last_incomplete_tasks") or []
        if remembered:
            tasks = list(remembered)
        else:
            tasks = _list_provider_tasks(user, provider)
        if not tasks:
            return None, "You have no incomplete tasks to mark done."
        ids = [t["id"] for t in tasks if t.get("id")]
        if not ids:
            return None, "You have no incomplete tasks to mark done."
        resolved = dict(payload)
        resolved.pop("title", None)
        resolved.pop("complete_all", None)
        resolved["task_ids"] = ids
        resolved["complete_all"] = True
        resolved["count"] = len(ids)
        # Keep a single task_id so older clients still see a write shape; the
        # execute/approve loop prefers task_ids when present.
        resolved["task_id"] = ids[0]
        return resolved, None

    title = (collected.get("title") or "").strip()
    if not title:
        return None, "Which task did you mean? Please tell me the task name."
    task_id, error = _resolve_task_by_title(user, provider, title)
    if error:
        return None, error
    resolved = dict(payload)
    resolved["task_id"] = task_id
    # `title` was only the lookup key. For update, the new title lives in
    # newTitle; promote it (so the connector renames). Otherwise drop it so a
    # complete/delete/notes-only update never accidentally renames the task.
    new_title = (collected.get("newTitle") or "").strip()
    if tool in ("tasks_update_task", "microsoft_todo_update_task") and new_title:
        resolved["title"] = new_title
    else:
        resolved.pop("title", None)
    resolved.pop("newTitle", None)
    return resolved, None


# Tools whose location fields can mean "the user's current position". The first
# field is the primary one an implicit "here" fills.
_LOCATION_FIELDS = {
    "maps_get_directions": ("origin", "destination"),
    "maps_distance_matrix": ("origins", "destinations"),
    "maps_reverse_geocode": ("location",),
    "weather_current": ("location",),
    "weather_hourly": ("location",),
    "weather_forecast": ("location",),
    "travel_plan_trip": ("origin", "destination"),
}

# Tools where an EMPTY primary field means "here": the query is inherently about
# the user's own position ("where am I", "take me to X" starts from here). If no
# location is available these return needs_location (prompt to share location).
_HERE_WHEN_BLANK = {"maps_reverse_geocode", "travel_plan_trip"}

# Tools that DEFAULT to the user's current location when no place is named — but
# only if a location is actually available. "what's the weather" with a known/
# fresh device location answers for here (like every weather assistant); with NO
# location it falls through to a normal "which city?" question rather than a
# permission prompt — so we infer when we can and ask when we can't, never guess.
_DEFAULT_TO_HERE_IF_AVAILABLE = {"weather_current", "weather_hourly", "weather_forecast"}


def _resolve_here(schema, collected: dict, message: str, user_location: dict | None,
                  config=None, client_ip: str | None = None):
    """Substitute 'here'/'my location' with the user's coordinates.

    Returns ``"needs_location"`` when the request references the user's location
    but no coordinates are available, so the caller can prompt for permission.
    Mutates ``collected`` in place otherwise.
    """
    fields = _LOCATION_FIELDS.get(schema.tool)
    if not fields:
        return None

    coords = location_mod.coords_str(user_location)
    primary = fields[0]

    # Fill an implicit "here":
    #  - the tool is inherently about the user ("where am I"), or
    #  - the message says so ("weather near me", "from here"), or
    #  - it's a default-to-here tool (weather) with no place named AND we actually
    #    have a location. When we don't, we deliberately leave it blank so the
    #    normal "which city?" question is asked rather than guessing a place.
    if not collected.get(primary):
        # Explicit lat/lng in the message beats "here" for reverse geocode —
        # "What address is at latitude 12.97…" must not demand device GPS.
        if schema.tool == "maps_reverse_geocode":
            m = re.search(
                r"(?:latitude|lat)\s*[:=]?\s*(-?\d+(?:\.\d+)?)"
                r"[^\d\-]+"
                r"(?:longitude|long|lng|lon)\s*[:=]?\s*(-?\d+(?:\.\d+)?)",
                message or "", re.I,
            )
            if not m:
                m = re.search(
                    r"(-?\d{1,2}\.\d{2,})\s*[,/\s]\s*(-?\d{1,3}\.\d{2,})",
                    message or "",
                )
            if m:
                collected["location"] = f"{m.group(1)},{m.group(2)}"
        if not collected.get(primary):
            if schema.tool in _HERE_WHEN_BLANK or location_mod.message_implies_here(message):
                collected[primary] = "here"
            elif schema.tool in _DEFAULT_TO_HERE_IF_AVAILABLE and coords:
                collected[primary] = "here"

    # WEATHER-ONLY approximate fallback: no device position (blocked/absent GPS)
    # and no place named — rather than asking "which city?", answer for the
    # user's approximate, IP-derived location. Scoped strictly to the weather
    # tools; exact-location / directions / travel never see IP coordinates, since
    # that would silently present a coarse guess as the user's real position.
    if (
        not collected.get(primary)
        and not coords
        and schema.tool in _DEFAULT_TO_HERE_IF_AVAILABLE
        and config is not None
        and client_ip
    ):
        try:
            from app.services import ip_geolocation
            approx = ip_geolocation.locate(client_ip, config)
        except Exception:  # noqa: BLE001 — approx location is advisory; never break a turn
            approx = None
        if approx:
            # Prefer the city name so the weather answer reads as a place ("weather
            # of Mumbai …"), naming the location it used; fall back to "lat,lng"
            # only when the provider gave no city.
            collected[primary] = approx.get("city") or ip_geolocation.coords_str(approx)

    needs_location = False
    for field in fields:
        value = collected.get(field)
        if isinstance(value, list):  # distance_matrix origins/destinations
            resolved = []
            for item in value:
                if location_mod.is_here_token(item):
                    resolved.append(coords) if coords else resolved.append(item)
                    needs_location = needs_location or not coords
                else:
                    resolved.append(item)
            collected[field] = resolved
        elif location_mod.is_here_token(value):
            if coords:
                collected[field] = coords
            else:
                needs_location = True

    return "needs_location" if needs_location else None


def _apply_weather_location_context(schema, collected: dict, message: str,
                                    calendar_context: dict | None) -> None:
    """Weather location priority (mutates ``collected``):

    1. Explicit city (already in collected)
    2. "My location" / here override / affirmation of resolved place
    3. Current device location (left blank → ``_resolve_here`` fills when available)
    4. Previous weather location (true follow-ups only)
    5–6. Profile / ask — handled downstream when still blank
    """
    if schema.tool not in _WEATHER_TOOLS:
        return
    ctx = calendar_context if isinstance(calendar_context, dict) else {}
    if location_mod.message_wants_current_location(message):
        collected["location"] = "my location"
        return
    if location_mod.is_location_affirmation(message) or location_mod.is_bare_weather_demand(message):
        # Affirm / "just tell me the weather" → keep resolved place or GPS (blank→here).
        prev = ctx.get("active_weather_location")
        if prev:
            collected["location"] = prev
        elif not collected.get("location"):
            collected["location"] = "my location"
        return
    if collected.get("location"):
        return
    prev = ctx.get("active_weather_location")
    if prev and (
        location_mod.is_weather_followup(message)
        or ctx.get("weather_clarification_resolved")
    ):
        collected["location"] = prev


def _apply_weather_time_scope(schema, collected: dict, message: str,
                              calendar_context: dict | None):
    """Remap weather tool + params from temporal cues (later today → hourly).

    Returns possibly-replaced schema. Mutates ``collected`` and calendar_context.
    """
    if schema is None or schema.tool not in _WEATHER_TOOLS:
        return schema
    scope = location_mod.weather_time_scope(message)
    tool = scope.get("tool")
    if not tool:
        return schema
    new_schema = intent_schemas.for_tool(tool) or schema
    for key in ("hours", "days", "scope", "focus"):
        if scope.get(key) is not None:
            collected[key] = scope[key]
    # Drop params that don't belong on the chosen tool.
    if tool == "weather_current":
        for k in ("hours", "days", "scope"):
            collected.pop(k, None)
    elif tool == "weather_hourly":
        collected.pop("days", None)
        collected.pop("scope", None)
    elif tool == "weather_forecast":
        collected.pop("hours", None)
    ctx = calendar_context if isinstance(calendar_context, dict) else None
    if ctx is not None:
        if scope.get("time_scope"):
            ctx["weather_time_scope"] = scope["time_scope"]
        if scope.get("granularity"):
            ctx["weather_forecast_granularity"] = scope["granularity"]
    return new_schema


_LOCATION_DETECT_EXPLAIN = (
    "I can use your current location when the app has location permission and a "
    "recent device fix (or an approximate network location for weather). I can't "
    "invent a place — please allow location access, or tell me a city to check."
)


# Verbs/phrasings that mean "tell me what this file contains" — used only when a
# file is attached to the turn, to keep a content question about the file from
# falling through to an unrelated automation (e.g. mail search).
# A verb that means "tell me what this file is/contains".
_CONTENT_VERB = re.compile(
    r"\b(read|describe|explain|summar(?:ise|ize)|translate|transcribe|caption|"
    r"analys[ez]e?|interpret|decode|tell|identify|check)\b",
    re.I,
)
# Words that point at the attached file. "it/this/that" are weak (ambiguous), the
# rest are strong (clearly the upload).
_FILE_NOUN = re.compile(
    r"\b(it|this|that|image|images|photo|photos|picture|pic|file|files|pdf|"
    r"doc|document|screenshot|attachment|scan)\b",
    re.I,
)
_STRONG_FILE_NOUN = re.compile(
    r"\b(this|that|image|images|photo|photos|picture|pic|file|files|pdf|"
    r"doc|document|screenshot|attachment|scan)\b",
    re.I,
)
_WHAT_CONTENT = re.compile(
    r"\bwhat(?:'?s| is| are| does)?\b.*\b(say|saying|says|about|in|inside|"
    r"contain|contains|mean|means|written|write|show|showing)\b",
    re.I,
)
_WHAT_IS_THIS = re.compile(
    r"\bwhat(?:'?s| is| are)?\s+(?:this|that|it|the\s+(?:image|photo|picture|"
    r"pic|file|pdf|doc|document|screenshot))\b",
    re.I,
)
# A question opener — "who is in this photo", "is this a receipt", "how much …".
_QUESTION_LEAD = re.compile(
    r"^\s*(what'?s?|who'?s?|where'?s?|when'?s?|why|how|which|is|are|does|do|can|could|tell)\b",
    re.I,
)


def _is_attachment_content_question(message: str) -> bool:
    """True when the message asks about a file's *contents* (not an automation).

    Meant to fire for "what is it saying", "what's in the image", "read this",
    "describe the photo", "tell me about this", "who is in this picture" — but not
    for a real command that merely happens to carry a file ("add a calendar
    event", "send an email …"). Only consulted when a file is attached to the turn.
    """
    low = (message or "").strip()
    if not low:
        return False
    if _CONTENT_VERB.search(low) and _FILE_NOUN.search(low):
        return True
    if _WHAT_CONTENT.search(low):
        return True
    if _WHAT_IS_THIS.search(low):
        return True
    # A plain question that points at the upload ("is this a receipt?").
    if _QUESTION_LEAD.search(low) and _STRONG_FILE_NOUN.search(low):
        return True
    return False


def _attachment_unreadable_message(att: dict) -> str:
    name = (att or {}).get("filename") or "your file"
    return (
        f"I've saved your file ({name}) 📎 — but I can't read a file's contents yet, "
        "so I can't tell you what's inside it or what it says. I can still add calendar "
        "events, set up meetings, send emails, check your schedule, and manage tasks "
        "and contacts."
    )


def _run_vision(config, images, message, history, on_chunk):
    """Answer via vision, streaming chunks through ``on_chunk`` when given.

    Blocking (``vision.read_conversation``) when ``on_chunk`` is ``None`` — the
    exact behavior every existing caller/test relies on; when a caller wants
    incremental delivery (the streaming chat endpoint), it drains
    ``vision.stream_conversation`` instead and reports each delta as it arrives.
    """
    if on_chunk is None:
        return vision.read_conversation(config, images, message, history=history)
    chunks = []
    for delta in vision.stream_conversation(config, images, message, history=history):
        chunks.append(delta)
        on_chunk(delta)
    return "".join(chunks).strip() or None


# Free-form reply kinds that are themselves a direct question the user must
# answer inline ("Google or Microsoft?", "allow location") — offering next-step
# chips there would compete with the answer we're waiting on, so we skip them.
_NO_SUGGEST_REPLIES = {"clarify_provider", "needs_location"}


def collect(user, config, message: str, state: dict | None, now: datetime | None = None,
            conversation_id: str | None = None, user_location: dict | None = None,
            attachment_ids: list | None = None, timezone: str | None = None,
            client_ip: str | None = None,
            on_chunk: Callable[[str], None] | None = None) -> dict:
    """Route one chat turn, then attach contextual follow-up suggestions.

    Tool-matched results already carry `suggestions` (see the `base` dict); this
    wrapper fills the gap for free-form prose replies (vision/attachment answers,
    memory-informed answers, smalltalk) so the chat always offers next steps.
    """
    trace = pipeline_trace.PipelineTrace(message)
    result = _collect_impl(
        user, config, message, state, now=now, conversation_id=conversation_id,
        user_location=user_location, attachment_ids=attachment_ids, timezone=timezone,
        client_ip=client_ip, on_chunk=on_chunk, trace=trace,
    )
    result = _ensure_nonempty_reply(result, message)
    trace.set(
        selected_tool=result.get("tool") or result.get("reply"),
        reply_kind=result.get("reply"),
        final_response=(result.get("message") or result.get("ask") or "")[:500],
        entities=result.get("collected"),
        tool_args=result.get("payload"),
    )
    debug = trace.emit()
    if isinstance(result, dict):
        result.setdefault("pipeline_debug", debug)
    _attach_followups(user, config, message, conversation_id, result)
    _sync_pending_confirm(conversation_id, result)
    _sync_calendar_context(conversation_id, result)
    if isinstance(result, dict):
        st = result.get("state") if isinstance(result.get("state"), dict) else {}
        ctx = st.get("calendar_context") if isinstance(st.get("calendar_context"), dict) else {}
        slots = st.get("collected") if isinstance(st.get("collected"), dict) else result.get("collected")
        filled = {
            k: v for k, v in (slots or {}).items()
            if v not in (None, "", [], {})
        }
        log.info(
            "[Orchestrator] intent=%s stage=%s filled=%s reply=%s",
            st.get("intent") or result.get("intent"),
            ctx.get(meeting_workflow.STAGE_KEY) or "n/a",
            sorted(filled.keys()),
            result.get("reply") or ("ask" if result.get("ask") else result.get("tool")),
        )
    return result


_EMPTY_REPLY_FALLBACK = (
    "I couldn't produce a clear answer for that just now. "
    "Try rephrasing — for example check your inbox, contacts, or calendar — "
    "or tell me which of those you meant."
)


# Human fallbacks when a structured `reply` kind ships without message/ask.
# Keep in sync with talo-native COLLECT_KIND_HUMAN_COPY for the P0 leak set.
_KIND_HUMAN_COPY = {
    "attendee_confirm": (
        "I found a contact match — confirm the attendee, then I'll schedule."
    ),
    "attendee_email": "What's the email address for that attendee?",
    "gmail_read_only": "Gmail is read-only here, so I can't send mail.",
    "mail_bulk_unsupported": (
        "I can search and summarise your mail, but I can't mark messages as "
        "read, archive, or clear them from here."
    ),
    "contacts_search": "Here's what I found in Contacts:",
    "contacts_list": "Here are your contacts:",
    "schedule_conflict": "That time conflicts with something on your calendar.",
    "clarify_provider": "Which account should I use — Google or Microsoft?",
    "not_connected": (
        "That app isn't connected yet. Link it in Connect Apps, then try again."
    ),
    "executed": "Done.",
    "execute_error": "Something went wrong applying that. Please try again.",
    "delete_scope": "Should I delete just this occurrence, or the whole series?",
    "needs_location": (
        "I need your location permission to answer that. Please allow access and try again."
    ),
    "event_selection": "Which event did you mean?",
    "conflict_cancelled": "Okay — I cancelled that scheduling conflict check.",
    "confirm": "Ready to proceed. Confirm to apply.",
    "refused": "I can't help with that request.",
}


def _ensure_nonempty_reply(result: dict | None, user_message: str = "") -> dict:
    """Every turn must surface a non-empty assistant message or ask when it is
    a free-form reply. Machine `reply` kinds always get human `message` (from
    summary or kind map) so clients never show snake_case. Never invents success
    for write confirms that still need /execute."""
    if not isinstance(result, dict):
        return {"matched": False, "reply": "empty_guard", "message": _EMPTY_REPLY_FALLBACK}

    out = dict(result)
    text = (out.get("message") or out.get("ask") or "").strip()
    if not text:
        summary = (out.get("summary") or "").strip()
        if summary:
            out["message"] = summary
            text = summary
    if not text:
        kind = (out.get("reply") or "").strip()
        mapped = _KIND_HUMAN_COPY.get(kind)
        if mapped:
            out["message"] = mapped
            text = mapped

    if text:
        return out

    # Matched/complete tool payloads without prose are left alone (client /execute).
    if out.get("matched") and out.get("complete"):
        return out
    # Slot-filling still in progress with questions is fine.
    if out.get("matched") and out.get("questions"):
        return out

    log.warning(
        "collect: empty assistant reply for %r (reply=%r tool=%r) — applying fallback",
        (user_message or "")[:120], out.get("reply"), out.get("tool"),
    )
    out["matched"] = False
    out["reply"] = out.get("reply") or "empty_guard"
    out["message"] = _EMPTY_REPLY_FALLBACK
    return out


def _sync_calendar_context(conversation_id, result: dict) -> None:
    """Persist this turn's calendar event-memory server-side so a follow-up
    resolves the same event even if the client drops `state` after a terminal
    executed-write turn (which the frontend does not round-trip). Only writes
    when the turn produced event memory; a terminal reply that carries no state
    leaves the previously-stored memory untouched (so "add Jagan" after an
    executed create still finds last_created_event)."""
    if not conversation_id or not isinstance(result, dict):
        return
    state = result.get("state")
    ctx = state.get("calendar_context") if isinstance(state, dict) else None
    if isinstance(ctx, dict) and any(ctx.get(k) for k in _CALENDAR_MEMORY_KEYS):
        _remember_calendar_context(conversation_id, ctx)


def _sync_pending_confirm(conversation_id, result: dict) -> None:
    """Keep the server-side pending-confirmation stash in step with this turn: save
    it when the assistant asks a confirm question (so a client that drops `state`
    can recover it), and drop it once the turn resolves — the action executed, or
    the flow moved on to anything that isn't another confirm prompt."""
    if not conversation_id or not isinstance(result, dict):
        return
    reply = result.get("reply")
    state = result.get("state")
    if reply in _CONFIRM_REPLIES and isinstance(state, dict):
        _remember_pending_confirm(conversation_id, state)
    else:
        _clear_pending_confirm(conversation_id)


def _attach_followups(user, config, message: str, conversation_id, result) -> None:
    """Best-effort: add up to 4 follow-up suggestions to a prose reply in place.

    Only for unmatched (non-tool) replies that don't already have suggestions and
    aren't themselves a pending question. Gated on the LLM assist being enabled —
    without it there is nothing context-aware to offer for a schema-less reply.
    Never raises; a failure just means no chips this turn.
    """
    if not isinstance(result, dict):
        return
    if result.get("matched") is not False or result.get("suggestions") is not None:
        return
    if result.get("reply") in _NO_SUGGEST_REPLIES:
        return
    if not llm_extractor.is_enabled(config):
        return
    try:
        history_messages = conversation_context.load_recent_messages(user, conversation_id)
        history_text = conversation_context.build_history_text(history_messages)
        suggestions = conversation_context.follow_up_suggestions(
            config, None, history_text, message,
            user=user, preferred_provider=_recall_provider(conversation_id),
        )
        if suggestions:
            result["suggestions"] = suggestions
    except Exception:  # noqa: BLE001 — suggestions are optional; never break the reply
        log.exception("collect: follow-up suggestion generation failed")


_EMAIL_QUERY_RE = re.compile(
    r"\b(e-?mails?|inbox|unread|messages?|gmail|mailbox|any (?:new )?mail|"
    r"anything new|any updates?|anything important|what'?s new|caught up)\b",
    re.I,
)

# Phrasings that should be answered inline in chat (email_result) instead of
# returning a matched search payload for a separate /execute call. Keep this
# narrow — dated/sender searches ("emails yesterday", "from Taj") still use
# the schema + /execute path.
_INLINE_MAIL_READ_RE = re.compile(
    r"\b(?:do i have\b.{0,40}\b(?:(?:e-?)?mails?|emails?|inbox)\b|"
    r"any (?:new )?mail\b|anything new\b|what'?s new\b|"
    r"what (?:(?:e-?)?mails?|emails?) do i have\b|"
    r"show(?:\s+me)?\s+my\s+(?:(?:e-?)?mails?|emails?|inbox)\b|"
    r"list(?:\s+my)?\s+(?:(?:e-?)?mails?|emails?)\b|"
    r"check(?:\s+my)?\s+(?:(?:e-?)?mails?|emails?|inbox)\b)\b",
    re.I,
)


def _is_inline_mail_read(message: str) -> bool:
    text = domain_router._without_email_addresses(message or "")
    if gmail_query.has_filters_beyond_unread(text):
        return False
    return bool(_INLINE_MAIL_READ_RE.search(text) or gmail_query.is_broad_mail_listing(text)
                or gmail_query.is_broad_unread_listing(text)
                or gmail_query.is_unread_attention_ask(text))


def _looks_like_email_query(message: str) -> bool:
    """Broad recall check: is this message a data-seeking MAIL request? Used only
    as a fallback when no tool matched, so it errs toward routing to a search
    rather than letting a mail phrasing fall through to an off-topic reply.

    Address literals are stripped first so a contact pick like
    ``Rizwan (user@gmail.com)`` is never treated as a Gmail mailbox ask.
    """
    return bool(_EMAIL_QUERY_RE.search(domain_router._without_email_addresses(message or "")))


def _email_read_answer(user, config, message, now, conversation_id, referenced, on_chunk):
    """Answer an email-retrieval query inline: retrieve ONCE, then an answer-first
    NL summary (LLM, else deterministic) plus the structured list so the client can
    still render clickable cards (hybrid). Returns the envelope, or ``None`` to fall
    back (Gmail not connected / upstream error) so the caller keeps its existing
    behaviour. Persists the result as email context so follow-ups resolve over it.
    """
    if not pp.has_service(user, "gmail"):
        return None
    query = gmail_query.build_gmail_query(message, now, user=user)
    result = email_flow.search(user, query, max_results=10)
    if result is None:
        return None
    messages = result.get("messages") or []
    # Inbox-unread broad listings always need the exact badge count
    # (threadsUnread — conversations, matching Gmail UI; listing page caps
    # at max_results; resultSizeEstimate is approximate/inflated).
    total = (email_flow.count(user, query)
             if gmail_query.is_inbox_unread_query(query) else None)
    if not messages:
        env = {"matched": False, "reply": "email_result",
               "message": read_response.empty_state_email(message),
               "referenced_attachment": referenced}
    else:
        _remember_email_context(
            conversation_id, email_flow.email_context_results(messages),
            total=total if total is not None else result.get("count"),
            query=query,
        )
        env = {
            "matched": False, "reply": "email_result",
            "message": read_response.summarize_email(config, message, messages, total=total),
            "result": {"messages": messages, "query": query,
                       "count": total if total is not None else result.get("count", len(messages)),
                       "display": "mail_list"},
            "referenced_attachment": referenced,
        }
    if on_chunk is not None:
        for word in env["message"].split(" "):
            on_chunk(word + " ")
    return env


def _stream_words(message: str, on_chunk) -> None:
    if on_chunk is not None:
        for word in (message or "").split(" "):
            on_chunk(word + " ")


def _day_bounds(target, now: datetime) -> tuple[str, str]:
    """ISO [start, end) window for a single calendar day in ``now``'s zone."""
    tz = now.tzinfo
    start = datetime(target.year, target.month, target.day, 0, 0, tzinfo=tz)
    end = start + timedelta(days=1)
    return start.isoformat(), end.isoformat()


def _event_attendee_phrase(event: dict) -> str:
    """"Rizwan" / "Rizwan and John" — the human guests on an event, excluding the
    user themselves and the organizer flag. Best-effort: Google's list carries
    attendees; Outlook's normalized list does not, so those simply show no "with"."""
    names: list[str] = []
    for a in event.get("attendees") or []:
        if not isinstance(a, dict) or a.get("self") or a.get("organizer"):
            continue
        nm = a.get("displayName") or a.get("name")
        if not nm:
            email = a.get("email") or (a.get("emailAddress") or {}).get("address")
            if email:
                nm = email.split("@", 1)[0].replace(".", " ").replace("_", " ").title()
        if nm and nm not in names:
            names.append(nm)
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return f"{names[0]} and {names[1]}"
    return ", ".join(names[:-1]) + f", and {names[-1]}"


def _meeting_read_answer(user, message: str, now: datetime, referenced, on_chunk,
                         calendar_context: dict | None = None):
    """Inline answer for a meeting-READ question ("who am I meeting today?", "do I
    have meetings today?"): the day's events with who + when, and a friendly
    empty-state. Returns ``None`` (fall back to the client-rendered calendar list)
    when no calendar is connected. Reuses the same provider-aware read primitives
    as ``daily_overview`` -- it does not enter the create/availability flow.

    Reuses ``lastWindow`` when the message names no day (e.g. "any meetings?"
    after "tomorrow's tasks").
    """
    if not (pp.has_service(user, "calendar") or pp.has_service(user, "outlook_calendar")):
        return None
    calendar_context = calendar_context if isinstance(calendar_context, dict) else {}
    iso = calendar_flow.resolve_schedule_date(message, now, calendar_context)
    try:
        target = date.fromisoformat(iso)
    except ValueError:
        target = now.date()
        iso = target.isoformat()
    calendar_flow.remember_time_window(calendar_context, iso, "day")
    time_min, time_max = _day_bounds(target, now)
    payload = {"time_min": time_min, "time_max": time_max, "max_results": 25}
    rows: list[tuple[str, str]] = []
    for service, tool_name in (
        ("calendar", "calendar_list_events"),
        ("outlook_calendar", "outlook_calendar_list_events"),
    ):
        if not pp.has_service(user, service):
            continue
        try:
            result = tool_registry.run_read(user, tool_name, payload)
        except Exception:  # noqa: BLE001 -- one dead provider must not sink the answer
            log.warning("collect: meeting-read failed for %s", tool_name, exc_info=True)
            continue
        for e in (result or {}).get("events") or []:
            start = e.get("start")
            raw = (start.get("dateTime") or start.get("date") or "") if isinstance(start, dict) \
                else (e.get("start_time") or "")
            label = raw[11:16] if "T" in raw else "All day"
            title = e.get("summary") or e.get("title") or "(untitled)"
            who = _event_attendee_phrase(e)
            rows.append((raw, f"{label} — {title}" + (f" — with {who}" if who else "")))
    when = "today" if target == now.date() else f"{target.strftime('%A')}, {target.day} {target.strftime('%B')}"
    if not rows:
        msg = (
            f"You don't have any meetings scheduled for {when}. "
            "Would you like me to add something to your calendar?"
        )
    else:
        rows.sort(key=lambda r: r[0])
        lead = "Today you have" if target == now.date() else f"On {when} you have"
        noun = "meeting" if len(rows) == 1 else "meetings"
        msg = f"{lead} {len(rows)} {noun}:\n" + "\n".join(f"• {text}" for _, text in rows)
    _stream_words(msg, on_chunk)
    return {
        "matched": False, "reply": "calendar_read", "message": msg,
        "referenced_attachment": referenced,
        "state": calendar_flow.state_with_calendar_context(
            "list_events", {"startDate": iso}, [], calendar_context,
        ),
    }


# Address-book entries that are NOT real people — automated senders, notification
# bots, mailing lists, and calendar-resource / group addresses. A contacts list
# must exclude these. Reuses the attendee-resolution automated filter (unchanged)
# and adds a few contacts-specific patterns. Scoped to the list_contacts flow.
_CONTACT_JUNK_DOMAINS = (
    "group.calendar.google.com", "resource.calendar.google.com",
    "docs.google.com", "bounces.google.com", "calendar-notification.google.com",
)
_CONTACT_JUNK_LOCAL_RE = re.compile(
    r"(?:^|[.\-_+])(?:account-security|drive-shares?|calendar-notification|"
    r"comments|group|via)(?:$|[.\-_+])",
    re.I,
)


def _is_non_contact_address(email: str) -> bool:
    """True for an address that should never appear in a CONTACTS list (a
    notification/bot/mailing-list/calendar-resource identity, not a person)."""
    from app.services.sender_resolution_service import _is_automated_address
    email = (email or "").strip().lower()
    if "@" not in email:
        return True
    if _is_automated_address(email):
        return True
    local, domain = email.split("@", 1)
    if any(d in domain for d in _CONTACT_JUNK_DOMAINS):
        return True
    return bool(_CONTACT_JUNK_LOCAL_RE.search(local))


def _normalize_phone(value: str | None) -> str:
    """Digits only, so "+91 98765-43210", "(98765) 43210" and "9876543210" all
    compare equal for phone-number search."""
    return re.sub(r"\D", "", value or "")


def _phone_match_keys(digits: str) -> set[str]:
    """Normalized variants for comparison (full digits + without country code).

    Strips leading ``00`` / common country prefixes and also keeps the last 10
    digits so ``8885851826``, ``+91 88858 51826`` and ``+91-8885851826`` match.
    """
    d = _normalize_phone(digits)
    if not d:
        return set()
    keys = {d}
    if d.startswith("00") and len(d) > 10:
        keys.add(d[2:])
        d = d[2:]
    # Keep national number (last 10) when an international prefix is present.
    if len(d) > 10:
        keys.add(d[-10:])
    # India (+91) and similar 1–3 digit country codes before a 10-digit local.
    for prefix_len in (1, 2, 3):
        if len(d) >= 10 + prefix_len:
            keys.add(d[prefix_len:])
    return {k for k in keys if len(k) >= 7}


def _phones_match(query_digits: str, contact_digits: str) -> tuple[bool, bool]:
    """Return ``(exact_digit_match, normalized_variant_match)``."""
    q = _normalize_phone(query_digits)
    c = _normalize_phone(contact_digits)
    if not q or not c:
        return False, False
    if q == c:
        return True, True
    qk, ck = _phone_match_keys(q), _phone_match_keys(c)
    if qk & ck:
        return False, True
    # Conservative suffix match for truncated queries (min 7 digits).
    for a in qk:
        for b in ck:
            if len(a) >= 7 and len(b) >= 7 and (a.endswith(b) or b.endswith(a)):
                return False, True
    return False, False


def _contact_phone_list(c: dict) -> list[str]:
    phones = []
    seen = set()
    for p in (c.get("phones") or []):
        if p and p not in seen:
            seen.add(p)
            phones.append(p)
    primary = c.get("phone") or c.get("mobile_phone")
    if primary and primary not in seen:
        phones.insert(0, primary)
    return phones


def _gather_contacts(user) -> list[dict] | None:
    """Every REAL address-book contact (Google + Outlook / user-created), filtered
    of automated/notification/resource identities and de-duplicated by primary
    email (or phone when email-less). Each row: name, emails, phone(s). Returns
    ``None`` when no contacts service is connected."""
    connected = [
        (svc, tool_name) for svc, tool_name in
        (("contacts", "contacts_list_contacts"), ("outlook_contacts", "outlook_contacts_list_contacts"))
        if pp.has_service(user, svc)
    ]
    if not connected:
        return None
    seen_email: set[str] = set()
    seen_phone: set[str] = set()
    rows: list[dict] = []
    for svc, tool_name in connected:
        try:
            result = tool_registry.run_read(user, tool_name, {"max_results": 50})
        except Exception:  # noqa: BLE001 -- one dead provider must not sink the answer
            log.warning("collect: contacts read failed for %s", tool_name, exc_info=True)
            continue
        for c in (result or {}).get("contacts") or []:
            raw_emails = c.get("emails") or ([c["email"]] if c.get("email") else [])
            emails = [e.lower() for e in raw_emails if e and not _is_non_contact_address(e)]
            primary = emails[0] if emails else ""
            phones = _contact_phone_list(c)
            phone_keys = set()
            for p in phones:
                phone_keys |= _phone_match_keys(p)
            if primary and primary in seen_email:
                continue
            if not primary and phone_keys and phone_keys & seen_phone:
                continue
            if not primary and not phones:
                # Nothing to identify the contact by — skip empty shells.
                continue
            if primary:
                seen_email.add(primary)
            seen_phone |= phone_keys
            if phones:
                log.info(
                    "contacts.gather saved name=%r email=%s phones=%s",
                    (c.get("display_name") or c.get("name") or "").strip(),
                    primary or None, phones[:5],
                )
            rows.append({
                "name": (c.get("display_name") or c.get("name") or "").strip()
                        or primary or (phones[0] if phones else "Unknown"),
                "given": (c.get("given_name") or "").strip(),
                "family": (c.get("family_name") or c.get("surname") or "").strip(),
                "nickname": (c.get("nickname") or "").strip(),
                "email": primary,
                "emails": emails,
                "phone": phones[0] if phones else None,
                "phones": phones,
                "service": svc,
                "resource_name": c.get("resource_name"),
                "contact_id": c.get("id"),
            })
    return rows


def _contact_public(c: dict) -> dict:
    """The structured contact the client renders (result.contacts)."""
    return {
        "name": c["name"],
        "email": c.get("email") or None,
        "phone": c.get("phone"),
        "phones": c.get("phones") or ([c["phone"]] if c.get("phone") else []),
    }


def _contact_block(c: dict) -> str:
    """Plain contact card — name, Phone, Email (Epic contact lookup format)."""
    lines = [c["name"]]
    phone = c.get("phone")
    lines.append(f"Phone: {phone}" if phone else "Phone: Not available")
    if c.get("email"):
        lines.append(f"Email: {c['email']}")
    return "\n".join(lines)


def _contacts_list_answer(user, referenced, on_chunk):
    """Inline answer for "list/show my contacts": ONLY real address-book contacts,
    each with display name, primary email and primary phone; sorted by name. See
    :func:`_gather_contacts`. Returns ``None`` when no contacts service is
    connected so the flow falls back to the connect prompt."""
    rows = _gather_contacts(user)
    if rows is None:
        return None
    rows.sort(key=lambda c: (c["name"] or c.get("email") or "").lower())
    contacts = [_contact_public(c) for c in rows]
    if not contacts:
        msg = "I couldn't find any contacts."
    else:
        n = len(contacts)
        msg = (f"You have {n} contact{'s' if n != 1 else ''}.\n\n"
               + "\n\n".join(_contact_block(c) for c in rows))
    _stream_words(msg, on_chunk)
    return {"matched": False, "reply": "contacts_list", "message": msg,
            "result": {"contacts": contacts, "count": len(contacts), "display": "contact_list"},
            "referenced_attachment": referenced}


# A contact lookup that doesn't use the word "contact": "<name>'s number/phone/
# email", "phone/email/number of/for <name>", or a "look up/find <digits>" phone
# search. Kept specific so it never steals a calendar/email/task request.
_CONTACT_LOOKUP_RE = re.compile(
    r"\b(?:'s|s')\s+(?:phone|mobile|cell|number|email|e-?mail|contact\s+details?)\b"
    r"|\b(?:phone|mobile|cell|contact)?\s*number\s+(?:of|for)\b"
    r"|\b(?:phone|mobile|cell)\s+number\b"
    r"|\b(?:email|e-?mail)\s+(?:address\s+)?(?:of|for)\b"
    r"|\b(?:look\s*up|find|search(?:\s+for)?|dial|call|text)\b[^\d]*\d[\d\s\-().]{5,}"
    r"|\bwhose\s+(?:number|contact|phone|mobile)\b"
    r"|\bwho\s+owns\b"
    r"|\bidentify\s+this\s+(?:number|phone|contact)\b"
    r"|\bsearch\s+number\b",
    re.I,
)

PENDING_PHONE_LOOKUP = "pending_phone_lookup"

_REVERSE_PHONE_ASK_RE = re.compile(
    r"\bwhose\s+(?:number|contact|phone|mobile)(?:\s+is\s+(?:this|that))?\s*[.!?]*\s*$"
    r"|\bwhose\s+(?:number|contact|phone|mobile)\s+is\s+(?:this|that)\b"
    r"|\bwho(?:se)?\s+owns\s+this\s+(?:number|phone|contact)?\b"
    r"|\bidentify\s+this\s+(?:number|phone|contact)\b"
    r"|\bwhose\s+contact\s+is\s+this\b",
    re.I,
)


def _is_contact_lookup(message: str) -> bool:
    return bool(_CONTACT_LOOKUP_RE.search(message or ""))


def _is_reverse_phone_ask(message: str) -> bool:
    """True when the user asks to identify a number but hasn't supplied digits yet."""
    text = (message or "").strip()
    if not text:
        return False
    if _normalize_phone(text) and len(_normalize_phone(text)) >= 7 and not re.search(r"[A-Za-z]{3,}", text):
        return False  # bare / embedded number → search now, don't ask
    # Has enough digits already in a sentence → single-turn search.
    if len(_normalize_phone(text)) >= 7 and _REVERSE_PHONE_ASK_RE.search(text):
        return False
    if len(_normalize_phone(text)) >= 7 and re.search(
        r"\b(?:whose|who\s+owns|find\s+contact|search\s+number|tell\s+me\s+whose)\b",
        text, re.I,
    ):
        return False
    return bool(_REVERSE_PHONE_ASK_RE.search(text))


def _contact_search_query(message: str) -> str:
    """The entity to search contacts by (name / email / phone), extracted from a
    full sentence via the shared :func:`slot_filler.extract_person_query` — so
    "is there any contact with the Rizwan" searches "Rizwan", never the whole
    sentence. Empty when the message names no target (falls back to the normal
    "whose contact?" slot-fill)."""
    return slot_filler.extract_person_query(message)


def _contact_match_rank(c: dict, ql: str, qphone: str, phoneish: bool) -> int | None:
    """Rank a contact against a query (lower = better), or ``None`` for no match.

    Priority: exact phone → normalized phone → email → contact name (exact /
    prefix / substring / email local-part).
    """
    name = (c.get("name") or "").casefold()
    fields = {name, (c.get("given") or "").casefold(),
              (c.get("family") or "").casefold(), (c.get("nickname") or "").casefold()}
    fields.discard("")
    emails = [e.casefold() for e in (c.get("emails") or [])]
    best_phone: int | None = None
    if phoneish and qphone:
        for p in _contact_phone_list(c):
            exact, normalized = _phones_match(qphone, p)
            if exact:
                best_phone = 0
                break
            if normalized:
                best_phone = 1 if best_phone is None else min(best_phone, 1)
        if best_phone is not None:
            return best_phone
        if not ql:
            return None
    if not ql:
        return None
    if ql in emails:
        return 2
    if ql in fields:
        return 3
    tokens = name.split()
    nick = (c.get("nickname") or "").casefold()
    if name.startswith(ql) or any(t.startswith(ql) for t in tokens) or (nick and nick.startswith(ql)):
        return 4
    if ql in name or (nick and ql in nick):
        return 5
    if any(ql in e.split("@", 1)[0] for e in emails):
        return 6
    return None


def _contacts_search_answer(user, query: str, referenced, on_chunk,
                            calendar_context: dict | None = None):
    """Inline answer for a contact SEARCH ("find John's contact", "what's
    Rizwan's number", "look up 98765..."): matches real contacts by name /
    first / last / nickname / email / (normalized) phone, ranks exact matches
    first, and shows the actual details. A miss says what was searched. Returns
    ``None`` when no contacts service is connected (fall back to slot-fill)."""
    rows = _gather_contacts(user)
    if rows is None:
        return None
    q = (query or "").strip()
    ql = q.casefold()
    qphone = _normalize_phone(q)
    phoneish = len(qphone) >= 7 and not re.search(r"[A-Za-z]{3,}", q)

    scored = []
    for c in rows:
        rank = _contact_match_rank(c, ql, qphone, phoneish)
        if rank is not None:
            scored.append((rank, (c["name"] or c.get("email") or "").lower(), c))
    scored.sort(key=lambda t: (t[0], t[1]))
    matches = [c for _, _, c in scored]
    # Email-only rows: refresh phones from the live People / Outlook search
    # rather than fabricating numbers. No-op when the provider has none.
    matches = [_enrich_contact_phones(user, c) for c in matches]

    if not matches:
        if phoneish:
            msg = f"I couldn't find any contact matching phone number {q}."
        else:
            msg = (f'I couldn\'t find a contact matching "{q}". '
                   "I searched by name, email and phone number — try a different name, "
                   "or add them to your contacts.")
        contacts: list[dict] = []
    else:
        if phoneish and len(matches) == 1:
            msg = _contact_block(matches[0])
        elif phoneish:
            msg = ("I found multiple contacts with that number:\n\n"
                   + "\n\n".join(_contact_block(c) for c in matches))
        else:
            head = (f'Here is the contact matching "{q}":' if len(matches) == 1
                    else f'Here are the {len(matches)} contacts matching "{q}":')
            msg = head + "\n\n" + "\n\n".join(_contact_block(c) for c in matches)
        contacts = [_contact_public(c) for c in matches]
        if isinstance(calendar_context, dict):
            if len(matches) == 1:
                _remember_contact(calendar_context, matches[0])
                calendar_context.pop("last_contact_results", None)
            else:
                calendar_context["last_contact_results"] = contacts
                calendar_context.pop("last_contact", None)
    _stream_words(msg, on_chunk)
    out = {"matched": False, "reply": "contacts_search", "message": msg,
           "result": {"contacts": contacts, "count": len(contacts), "query": q,
                      "display": "contact_list"},
           "referenced_attachment": referenced}
    if isinstance(calendar_context, dict) and (
        calendar_context.get("last_contact") or calendar_context.get("last_contact_results")
    ):
        out["state"] = calendar_flow.state_with_calendar_context(
            None, {}, [], calendar_context,
        )
    return out


def _enrich_contact_phones(user, contact: dict) -> dict:
    """If a matched contact has email/name but no phone, re-query the live
    address book once. Never invents a number — keeps null when provider has none."""
    if _contact_phone_list(contact):
        return contact
    query = (contact.get("email") or contact.get("name") or "").strip()
    if not query:
        return contact
    service = contact.get("service")
    tool = None
    if service == "contacts" and pp.has_service(user, "contacts"):
        tool = "contacts_search_contacts"
    elif service == "outlook_contacts" and pp.has_service(user, "outlook_contacts"):
        tool = "outlook_contacts_search_contacts"
    elif pp.has_service(user, "contacts"):
        tool = "contacts_search_contacts"
    elif pp.has_service(user, "outlook_contacts"):
        tool = "outlook_contacts_search_contacts"
    if not tool:
        return contact
    try:
        result = tool_registry.run_read(user, tool, {"query": query, "max_results": 5})
    except Exception:  # noqa: BLE001 — enrichment is best-effort
        log.info("contacts.enrich phone refresh failed tool=%s", tool, exc_info=True)
        return contact
    for hit in (result or {}).get("contacts") or []:
        phones = _contact_phone_list(hit)
        if not phones:
            continue
        # Prefer same email when both have one.
        hit_emails = {
            e.lower() for e in (hit.get("emails") or ([hit["email"]] if hit.get("email") else []))
            if e
        }
        mine = (contact.get("email") or "").lower()
        if mine and hit_emails and mine not in hit_emails:
            continue
        contact = dict(contact)
        contact["phone"] = phones[0]
        contact["phones"] = phones
        log.info("contacts.enrich filled phones for %r count=%d", contact.get("name"), len(phones))
        return contact
    return contact


def _ask_phone_lookup(calendar_context: dict, referenced, on_chunk) -> dict:
    """Enter pending reverse phone-lookup state (next message = the number)."""
    calendar_context[PENDING_PHONE_LOOKUP] = {"stage": "await_number"}
    msg = "Sure — send me the phone number and I'll look up whose contact it is."
    _stream_words(msg, on_chunk)
    return {
        "matched": False,
        "reply": "contacts_phone_lookup",
        "message": msg,
        "ask": msg,
        "referenced_attachment": referenced,
        "state": calendar_flow.state_with_calendar_context(None, {}, [], calendar_context),
    }


def _resume_phone_lookup(user, message: str, calendar_context: dict, referenced, on_chunk):
    """Continue a pending reverse phone lookup with the number the user sent."""
    pending = calendar_context.get(PENDING_PHONE_LOOKUP)
    if not isinstance(pending, dict):
        return None
    qphone = _normalize_phone(message)
    # User cancelled or changed topic without a number — clear and let normal
    # routing handle the message (caller sees None only when not a phone answer).
    if len(qphone) < 7:
        # Still looks like they're answering with a short/invalid number.
        if re.search(r"\d", message or "") or len((message or "").split()) <= 3:
            calendar_context.pop(PENDING_PHONE_LOOKUP, None)
            msg = ("That doesn't look like a phone number. "
                   "Send the digits (e.g. 8885851826) and I'll look it up.")
            _stream_words(msg, on_chunk)
            calendar_context[PENDING_PHONE_LOOKUP] = pending
            return {
                "matched": False,
                "reply": "contacts_phone_lookup",
                "message": msg,
                "ask": msg,
                "referenced_attachment": referenced,
                "state": calendar_flow.state_with_calendar_context(
                    None, {}, [], calendar_context,
                ),
            }
        calendar_context.pop(PENDING_PHONE_LOOKUP, None)
        return None
    calendar_context.pop(PENDING_PHONE_LOOKUP, None)
    # Prefer the raw digit run from the message for display.
    query = message.strip()
    pm = slot_filler._PHONE_RE.search(message or "")
    if pm:
        query = pm.group().strip(" ,.!?")
    elif qphone:
        query = qphone
    return _contacts_search_answer(
        user, query, referenced, on_chunk, calendar_context=calendar_context,
    )


def _resolve_contacts(rows: list[dict], target: str) -> list[dict]:
    """Contacts matching a target name/email (ranked, exact-first) — used to
    resolve which contact a write acts on."""
    tl = (target or "").strip().casefold()
    tphone = _normalize_phone(target)
    phoneish = len(tphone) >= 6 and not re.search(r"[A-Za-z]{3,}", target or "")
    scored = []
    for c in rows:
        rank = _contact_match_rank(c, tl, tphone, phoneish)
        if rank is not None:
            scored.append((rank, (c["name"] or c["email"]).lower(), c))
    scored.sort(key=lambda t: (t[0], t[1]))
    return [c for _, _, c in scored]


def _parse_contact_update(message: str) -> dict:
    """The field(s) to change on a contact update: {"email"|"mobile_phone"|
    "given_name"/"surname": value}. Only what the message actually specifies."""
    changes: dict = {}
    emails = slot_filler.find_emails(message)
    if emails:
        changes["email"] = emails[0]
    if re.search(r"\b(number|phone|mobile|cell)\b", message, re.I):
        m = re.search(r"\bto\s+(\+?\d[\d\s\-().]{4,}\d)", message)
        phone = (m.group(1) if m else None)
        if not phone:
            pm = re.search(r"\+?\d[\d\s\-().]{4,}\d", message)
            phone = pm.group() if pm else None
        if phone:
            changes["mobile_phone"] = phone.strip()
    nm = re.search(r"\b(?:name\s+to|rename\s+(?:to\s+)?)\s*([A-Za-z][\w'’.\-]*(?:\s+[A-Za-z][\w'’.\-]*){0,2})",
                   message, re.I)
    if nm:
        parts = nm.group(1).split()
        changes["given_name"] = parts[0]
        if len(parts) > 1:
            changes["surname"] = " ".join(parts[1:])
    return changes


def _execute_contact_write(user, contact: dict, action: str, changes: dict) -> dict:
    """Run an update/delete against the connector that holds ``contact``."""
    if contact.get("service") == "outlook_contacts":
        tool = f"outlook_contacts_{action}_contact"
        payload = {"contact_id": contact.get("contact_id")}
    else:
        tool = f"contacts_{action}_contact"
        payload = {"resource_name": contact.get("resource_name")}
    payload.update(changes or {})
    return execution_policy.run(user, tool, payload, confirmed=True)


def _contact_write_done_message(contact: dict, is_delete: bool, changes: dict) -> str:
    if is_delete:
        return f"Done — I've deleted {contact['name']} ({contact['email']}) from your contacts."
    parts = []
    if changes.get("email"):
        parts.append(f"email to {changes['email']}")
    if changes.get("mobile_phone"):
        parts.append(f"mobile to {changes['mobile_phone']}")
    if changes.get("given_name"):
        parts.append("name to " + " ".join(
            x for x in (changes.get("given_name"), changes.get("surname")) if x))
    what = ", ".join(parts) if parts else "details"
    return f"Done — I've updated {contact['name']}'s {what}."


def _finish_contact_write(user, contact: dict, tool: str, changes: dict, referenced, on_chunk):
    """Execute a resolved contact update/delete and return the terminal envelope."""
    is_delete = tool.endswith("delete_contact")

    def _reply(msg):
        _stream_words(msg, on_chunk)
        return {"matched": False, "reply": "contacts_write", "message": msg,
                "referenced_attachment": referenced}

    if is_delete:
        try:
            _execute_contact_write(user, contact, "delete", {})
        except Exception as exc:  # noqa: BLE001
            log.warning("collect: contact delete failed: %s", exc)
            return _reply(f"I couldn't delete {contact['name']} just now — please try again.")
        return _reply(_contact_write_done_message(contact, True, {}))
    if not changes:
        return _reply(f"What should I change for {contact['name']} — their email or phone number, and to what?")
    try:
        _execute_contact_write(user, contact, "update", changes)
    except Exception as exc:  # noqa: BLE001
        log.warning("collect: contact update failed: %s", exc)
        return _reply(f"I couldn't update {contact['name']} just now — please try again.")
    return _reply(_contact_write_done_message(contact, False, changes))


def _contact_selection_ask(user, message: str, tool: str, changes: dict, target: str | None,
                           rows: list[dict], matches: list[dict] | None,
                           calendar_context: dict, referenced, on_chunk):
    """Ask which contact to act on and stash ``pending_contact_write`` so the
    next turn's selection resumes the same update/delete (never re-routes to
    Gmail just because the pick contains ``@gmail.com``)."""
    is_delete = tool.endswith("delete_contact")
    if matches is None:
        msg = ("Which contact should I " + ("delete" if is_delete else "update")
               + "? Tell me their name or email.")
    elif not matches:
        msg = f'I couldn\'t find a contact named "{target}".'
        _stream_words(msg, on_chunk)
        return {"matched": False, "reply": "contacts_write", "message": msg,
                "referenced_attachment": referenced}
    else:
        listed = "\n".join(_contact_block(c) for c in matches)
        msg = (f'I found a few contacts matching "{target}":\n\n{listed}\n\n'
               "Which one? Tell me their full name or email.")
    calendar_context["pending_contact_write"] = {
        "tool": tool,
        "changes": dict(changes or {}),
        "target_hint": target or "",
        "candidate_emails": [c.get("email") for c in (matches or []) if c.get("email")],
    }
    _stream_words(msg, on_chunk)
    return {
        "matched": False,
        "reply": "contact_selection",
        "message": msg,
        "state": calendar_flow.state_with_calendar_context(None, {}, [], calendar_context),
        "referenced_attachment": referenced,
    }


def _resolve_pending_contact_pick(message: str, pending: dict, rows: list[dict]) -> list[dict]:
    """Contacts matching a disambiguation reply against the pending write."""
    emails = slot_filler.find_emails(message)
    if emails:
        wanted = {e.lower() for e in emails}
        picked = [c for c in rows if (c.get("email") or "").lower() in wanted
                  or any(e in wanted for e in (c.get("emails") or []))]
        if picked:
            return picked
    # Prefer resolving within the candidates we just offered when present.
    candidate_emails = {e.lower() for e in (pending.get("candidate_emails") or []) if e}
    pool = [c for c in rows if (c.get("email") or "").lower() in candidate_emails] if candidate_emails else rows
    target = slot_filler.extract_person_query(message)
    if not target and pending.get("target_hint"):
        # A bare affirmation after a single-target ask shouldn't invent a name;
        # require an explicit pick.
        return []
    if not target:
        return []
    return _resolve_contacts(pool or rows, target)


def _resume_contact_write(user, message: str, pending: dict, calendar_context: dict,
                          referenced, on_chunk):
    """Continue a paused contact update/delete after the user picks which contact."""
    rows = _gather_contacts(user)
    if rows is None:
        calendar_context.pop("pending_contact_write", None)
        return None
    tool = pending.get("tool") or "contacts_update_contact"
    changes = dict(pending.get("changes") or {})
    matches = _resolve_pending_contact_pick(message, pending, rows)
    if not matches:
        # Not a recognisable pick — drop the pause and let normal routing treat
        # this as a fresh message (mirrors pending_provider).
        calendar_context.pop("pending_contact_write", None)
        return None
    if len(matches) > 1:
        return _contact_selection_ask(
            user, message, tool, changes, slot_filler.extract_person_query(message) or pending.get("target_hint"),
            rows, matches, calendar_context, referenced, on_chunk,
        )
    calendar_context.pop("pending_contact_write", None)
    return _finish_contact_write(user, matches[0], tool, changes, referenced, on_chunk)


def _contact_write_target(message: str, changes: dict) -> str:
    """The contact NAME to update/delete — never the new phone/email value.

    "add a mobile number to Rizwan 8885851826" → Rizwan
    "update Rizwan's mobile to 98765" → Rizwan
    """
    text = message or ""
    # Strip values we're writing so they can't be mistaken for the target.
    for val in (changes.get("mobile_phone"), changes.get("email")):
        if val:
            text = text.replace(str(val), " ")
    text = slot_filler._PHONE_RE.sub(" ", text)
    for em in slot_filler.find_emails(text):
        text = text.replace(em, " ")
    text = re.sub(r"\s+", " ", text).strip()

    # "add … to|for NAME" — the person follows the preposition.
    m = re.search(
        r"\b(?:to|for)\s+([A-Za-z][A-Za-z'’.\-]*(?:\s+[A-Za-z][A-Za-z'’.\-]*){0,2})\b",
        text, re.I,
    )
    if m:
        cand = slot_filler._strip_possessive(m.group(1))
        if cand.lower() not in slot_filler._NON_NAME_WORDS:
            return cand

    # "update NAME's mobile to …" — drop the trailing value clause.
    stripped = re.sub(r"\bto\s+.+$", "", text, flags=re.I)
    return (slot_filler.extract_person_query(stripped, prefer_name=True)
            or slot_filler.extract_person_query(text, prefer_name=True))


def _task_reminder_answer(user, message: str, now: datetime, calendar_context: dict,
                          referenced, on_chunk):
    """Bind a bare 'set reminder for 5pm' to the conversation's active task."""
    task = reminder_resolution.active_task(calendar_context)
    if not task:
        return None

    def _reply(msg, **extra):
        _stream_words(msg, on_chunk)
        return {"matched": False, "reply": "task_reminder", "message": msg,
                "referenced_attachment": referenced, **extra}

    due = reminder_resolution.due_iso_from_message(message, now)
    if not due:
        return _reply(
            f"What time should I set the reminder on \"{task.get('title') or 'that task'}\"?"
        )
    tool = ("microsoft_todo_update_task" if task.get("service") == "microsoft_todo"
            else "tasks_update_task")
    if not pp.has_service(user, "microsoft_todo" if "todo" in tool else "tasks"):
        return None
    payload = {
        "task_id": task["id"],
        "task_list_id": task.get("task_list_id") or "@default",
        "due": due,
    }
    try:
        execution_policy.run(user, tool, payload, confirmed=True)
    except Exception as exc:  # noqa: BLE001
        log.warning("collect: task reminder failed: %s", exc)
        return _reply("I couldn't set that task reminder just now — please try again.")
    title = task.get("title") or "your task"
    when = due.replace("T", " at ").split("+")[0].split("Z")[0]
    calendar_context["last_selected_task"] = dict(task)
    return _reply(
        f'Done — I\'ve set a reminder on "{title}" for {when}.',
        state=calendar_flow.state_with_calendar_context(None, {}, [], calendar_context),
    )


def _contact_write_answer(user, message: str, tool: str, referenced, on_chunk,
                          calendar_context: dict | None = None):
    """Resolve the target contact by name and update/delete it. Reuses the same
    real-contacts source as the list/search flows, so email senders/attendees are
    never touched. Returns ``None`` when no contacts service is connected.

    Multi-match / missing-name asks stash ``pending_contact_write`` on
    ``calendar_context`` so the next turn's selection resumes this write instead
    of being reclassified as a new (often Gmail) request.
    """
    rows = _gather_contacts(user)
    if rows is None:
        return None
    calendar_context = calendar_context if isinstance(calendar_context, dict) else {}
    is_delete = tool.endswith("delete_contact")
    changes = {} if is_delete else _parse_contact_update(message)
    target = (_contact_write_target(message, changes) if not is_delete
              else slot_filler.extract_person_query(message, prefer_name=True)
              or slot_filler.extract_person_query(message))
    # Continuation: after a successful search, "delete her" / bare "update …"
    # without a new name uses the active contact.
    if not target:
        target = _active_contact_name(calendar_context, message)

    def _reply(msg):
        _stream_words(msg, on_chunk)
        return {"matched": False, "reply": "contacts_write", "message": msg,
                "referenced_attachment": referenced}

    if not target:
        return _contact_selection_ask(
            user, message, tool, changes, None, rows, None, calendar_context, referenced, on_chunk,
        )
    matches = _resolve_contacts(rows, target)
    if len(matches) != 1:
        return _contact_selection_ask(
            user, message, tool, changes, target, rows, matches, calendar_context, referenced, on_chunk,
        )
    return _finish_contact_write(user, matches[0], tool, changes, referenced, on_chunk)


def _route_detected_tool(user, config, message: str, tool: str | None, conversation_id,
                          calendar_context: dict, carried_schema, carried_collected: dict,
                          carried_asked: list, history_text: str | None, now: datetime,
                          referenced, on_chunk) -> dict | tuple:
    """Given an already-classified ``tool`` (a real tool name, an intent name,
    the ``knowledge_query``/``daily_overview`` sentinels, or ``None``), run the
    exact same routing a brand-new message gets: knowledge-base recall, the
    daily-overview merge, the unconnected-Tasks fallback, Google/Microsoft
    provider routing (including the Gmail-read-only guard and the ask-provider
    clarification), the search-refinement carry-over, and smalltalk/off-topic
    handling.

    Returns a terminal response dict (the caller should return it as-is), or
    ``(schema, collected, asked)`` for the caller to continue with at the
    shared extraction/completion tail.

    Extracted so that a pending suggestion's "this reply doesn't answer me"
    branch (see ``pending_conflict``/``pending_attendee_confirm`` in
    ``_collect_impl``) can treat a genuinely new, unrelated message with the
    exact same fidelity a brand-new turn gets -- the user's latest intent
    always outranks a pending suggestion.
    """
    # Knowledge-answer path: recall questions answer from the cross-app
    # knowledge base (a terminal, non-tool reply like the smalltalk fallback
    # below — never injected into slot-filling). On empty/failed KB answer,
    # fall through to normal routing.
    if tool == "knowledge_query":
        answer, kdebug = _answer_from_knowledge(config, user, conversation_id, message, on_chunk)
        if answer:
            return {"matched": False, "reply": "knowledge_reply", "message": answer,
                    "referenced_attachment": referenced, **kdebug}
        # The knowledge base had nothing — re-detect against live connectors so a
        # recall-shaped request ("emails from Taj") still does a live search
        # instead of dead-ending on an empty answer.
        tool = _detect_tool(config, message, history=history_text, now=now, skip_knowledge=True)
    # Bulk mark-read / archive / clear — no mail write API (Gmail read-only;
    # Outlook send-only). Refuse clearly instead of re-listing unread.
    if tool == "mail_bulk_unsupported" or _should_refuse_bulk_mail(
        message, history_text, conversation_id,
    ):
        return _mail_bulk_unsupported_reply(referenced)
    if tool == "daily_overview":
        iso = calendar_flow.resolve_schedule_date(message, now, calendar_context)
        try:
            target = date.fromisoformat(iso)
        except ValueError:
            target = now.date()
            iso = target.isoformat()
        calendar_flow.remember_time_window(calendar_context, iso, "day")
        answer = daily_overview.build_answer(user, now, target)
        return {
            "matched": False, "reply": "daily_overview", "message": answer,
            "referenced_attachment": referenced,
            "state": calendar_flow.state_with_calendar_context(
                None, {"startDate": iso}, [], calendar_context,
            ),
        }
    if tool == intent_plan.CLARIFY_DOMAIN:
        msg = intent_plan.CLARIFY_DOMAIN_MESSAGE
        _stream_words(msg, on_chunk)
        return {"matched": False, "reply": "clarify_domain", "message": msg,
                "referenced_attachment": referenced}
    if tool == reminder_resolution.CLARIFY_REMINDER:
        msg = reminder_resolution.CLARIFY_REMINDER_MESSAGE
        _stream_words(msg, on_chunk)
        return {"matched": False, "reply": "clarify_reminder_target", "message": msg,
                "referenced_attachment": referenced,
                "state": calendar_flow.state_with_calendar_context(
                    None, {}, [], calendar_context)}
    if tool == reminder_resolution.TASK_REMINDER:
        env = _task_reminder_answer(user, message, now, calendar_context, referenced, on_chunk)
        if env is not None:
            return env
    # A meeting-READ question ("who am I meeting today?", "do I have meetings
    # today?") lists the day's events inline (who + when) with a friendly
    # empty-state, instead of the client-rendered card list. Gated on the exact
    # read-question phrasing so a plain "what's on my calendar" list is untouched.
    if tool == "calendar_list_events" and calendar_flow.is_calendar_read_query(message):
        env = _meeting_read_answer(
            user, message, now, referenced, on_chunk, calendar_context=calendar_context,
        )
        if env is not None:
            return env
    # "List/show my contacts", "get me the contact list" -> the whole address
    # book inline, with a friendly empty-state. New route, so nothing existing
    # changes; falls back to normal connect handling when no contacts service.
    if tool == "contacts_list_contacts":
        env = _contacts_list_answer(user, referenced, on_chunk)
        if env is not None:
            return env
    # A contact SEARCH with the target already in the message ("find John's
    # contact", "what's Rizwan's number") is answered inline with the real
    # details + ranking. When no target is present ("find a contact") it falls
    # through to the normal "whose contact?" slot-fill.
    # Reverse asks ("Whose number is this?") stash pending_phone_lookup and wait
    # for the number on the next turn instead of listing every contact.
    if tool == "contacts_search_contacts":
        if _is_reverse_phone_ask(message):
            return _ask_phone_lookup(calendar_context, referenced, on_chunk)
        query = _contact_search_query(message)
        if query:
            env = _contacts_search_answer(
                user, query, referenced, on_chunk, calendar_context=calendar_context,
            )
            if env is not None:
                return env
        # Bare phone that extract_person_query missed — still try digits.
        qphone = _normalize_phone(message)
        if len(qphone) >= 7 and not re.search(r"[A-Za-z]{3,}", message or ""):
            env = _contacts_search_answer(
                user, message.strip(), referenced, on_chunk, calendar_context=calendar_context,
            )
            if env is not None:
                return env
    # Contact update/delete: resolve the named contact against the real address
    # book, then update the field / delete it (both providers). Falls back to the
    # connect prompt when no contacts service is connected.
    if tool in ("contacts_update_contact", "contacts_delete_contact"):
        env = _contact_write_answer(user, message, tool, referenced, on_chunk,
                                    calendar_context=calendar_context)
        if env is not None:
            return env
    if tool == "status_check":
        answer = status_verification.verify_last_event(user, calendar_context, message)
        return {"matched": False, "reply": "status_check", "message": answer,
                "referenced_attachment": referenced}
    if tool == "connection_status":
        # "Do I have Teams calendar?" / "is my Outlook connected?" — answered
        # truthfully from permission_policy, never by touching the calendar/mail.
        answer = reasoning.answer_connection_inquiry(user, config, message)
        return {"matched": False, "reply": "connection_status", "message": answer,
                "referenced_attachment": referenced}
    # Chat-inline Gmail/Outlook mailbox reads ("what mails do I have", "do I have
    # any mail?", "show my inbox") — answer now with email_result rather than
    # handing a bare search payload to /execute (which left empty bubbles when
    # the client never ran execute). Narrower "read the top emails" / deep-read
    # phrasings still use the schema+/execute path below.
    if tool in (
        "gmail_search_messages", "outlook_mail_search_messages",
        "gmail_list_unread", "outlook_mail_list_unread",
    ) and _is_inline_mail_read(message) and not (
        # Gmail-only inline answer would silently drop the other mailbox when
        # BOTH providers are connected — let the both-providers merge answer.
        pp.has_service(user, "gmail") and pp.has_service(user, "outlook_mail")
    ):
        env = _email_read_answer(user, config, message, now, conversation_id, referenced, on_chunk)
        if env is not None:
            return env
    tool = _fallback_tool_for_unconnected_tasks(user, tool, message)
    tool, ask_provider, provider = _route_by_connection(
        user, tool, message, preferred=_recall_provider(conversation_id))
    # Remember a concrete provider choice so this conversation never re-asks.
    _remember_provider(conversation_id, provider)
    # Gmail is strictly read-only (see gmail_connector.py) -- it no longer
    # registers a send_message capability at all, so tool_registry.get_spec
    # returns None for it, which would otherwise make the normal
    # `connector_key = spec.connector_key if spec else None` /
    # `"connected": ... if connector_key else True` logic below wrongly
    # report "connected" and slot-fill a request nothing can ever execute.
    # The `send_email` schema/routing itself stays intact only so Outlook
    # Mail's independently-derived twin keeps working (see
    # intent_schemas.py) -- handle both outcomes explicitly here, before
    # any of that downstream logic runs. Only fires once Gmail is
    # DEFINITIVELY the resolved provider (`provider == "google"`, which
    # `_route_by_connection` only returns when Gmail is connected, or
    # explicitly named while unconnected) -- everything else (ambiguous
    # "which provider?", a "both" cue, or nothing connected and no cue at
    # all) must fall through to the normal routing/field-collection below
    # exactly like every other tool, instead of guessing this means Gmail.
    if tool == "gmail_send_message" and provider == "google":
        if pp.has_service(user, "gmail"):
            return {"matched": False, "reply": "gmail_read_only",
                    "message": "Gmail is connected read-only here — I can't send or draft "
                               "from it. Connect Outlook Mail if you'd like to send email "
                               "from there.",
                    "referenced_attachment": referenced}
        return {"matched": False, "reply": "not_connected",
                "message": "Gmail isn't connected yet — connect it from the Dashboard, "
                           "then try again.",
                "referenced_attachment": referenced}
    if provider == "both":
        spec_check = tool_registry.get_spec(tool)
        if spec_check and spec_check.mode == "read":
            calendar_context["both_providers_tool"] = tool
        else:
            # Can't safely duplicate a write (send/create) across both
            # accounts -- ask for a single provider instead of guessing.
            ask_provider = True
    if ask_provider:
        calendar_context["pending_provider"] = {"tool": tool, "message": message}
        clarify_message = (
            "I can't send or create on both accounts at once — which one should I use, "
            "Google or Microsoft?"
            if provider == "both" else
            "You have both Google and Microsoft connected. Which should I use "
            "for this — Google or Microsoft?"
        )
        return {"matched": False, "reply": "clarify_provider",
                "message": clarify_message,
                "state": calendar_flow.state_with_calendar_context(None, {}, [], calendar_context),
                "referenced_attachment": referenced}
    # A bare refinement like "yesterday" or "unread" right after an email
    # search should continue that search, not fall through to the off-topic
    # reply. (The router can't classify "yesterday" on its own.)
    if (
        tool is None
        and carried_schema is not None
        and carried_schema.intent == "search_emails"
        and gmail_query.is_search_refinement(message)
    ):
        tool = carried_schema.tool
    schema = intent_schemas.resolve(tool) if tool else None
    if schema is None:
        # No tool matched (deterministic tool-routing above stays authoritative
        # and always runs first). We deliberately do NOT auto-send earlier
        # uploads here: an unrelated later message ("what's the weather?") must
        # never pull in a previously-attached file. A follow-up that genuinely
        # needs an earlier file resolves through the explicit-reference path
        # (attachment_query_target, keyword/content-cue gated) above; broader
        # relevance-gated retrieval of past attachments is a later phase.
        #
        # A data-seeking MAIL query that didn't map to a tool ("anything new?",
        # "what's in my inbox", "any updates?") must SEARCH, not fall through to an
        # off-topic context_reply. Only when Gmail is connected (else fall through
        # to the normal connect/offtopic handling), so a search is always attempted
        # before the assistant ever says it can't help.
        if _looks_like_email_query(message):
            email_env = _email_read_answer(
                user, config, message, now, conversation_id, referenced, on_chunk,
            )
            if email_env is not None:
                return email_env
        chat = smalltalk.reply(message)
        if chat["kind"] == "acknowledgment":
            # A bare "no"/"ok"/"never mind" with nothing pending -- close the
            # loop deterministically rather than spending an uncertain LLM
            # call on it. Text is config-driven (see CHAT_ACKNOWLEDGMENT_REPLY
            # in config.py), never hard-coded here.
            chat = {**chat, "message": config.get("CHAT_ACKNOWLEDGMENT_REPLY")}
        if chat["kind"] == "offtopic" and chat_reply.is_enabled(config):
            # Give the model a real, memory-aware shot at this before the
            # static refusal — the ONE call site where long-term memory /
            # cross-conversation retrieval actually reaches Gemini (e.g.
            # "we discussed OAuth yesterday" should pull that conversation
            # in rather than getting a blanket "I can't help with that").
            # Deterministic tool-routing above is untouched either way.
            if on_chunk is not None:
                context_answer, retrieval_debug = chat_reply.stream_reply(
                    config, user, conversation_id, message, on_chunk,
                )
            else:
                context_answer, retrieval_debug = chat_reply.reply(config, user, conversation_id, message)
            if context_answer:
                return {"matched": False, "reply": "context_reply", "message": context_answer,
                        "referenced_attachment": referenced, **retrieval_debug}

        if on_chunk is not None:
            # Smalltalk replies are static, pre-written strings — there is no
            # Gemini call to stream, so "streaming" is simulated by chunking
            # the known text word-by-word, purely for a consistent typing UX.
            for word in chat["message"].split(" "):
                on_chunk(word + " ")
        return {"matched": False, "reply": chat["kind"], "message": chat["message"],
                "referenced_attachment": referenced}
    # Bare "set a reminder" / "remind me 15 min before" after creating an event
    # must PATCH that event — not start an empty create_reminder (forgotten slots).
    if schema.intent == "create_reminder":
        attached = _try_attach_reminder_to_active_event(
            message, calendar_context,
            preferred_tool=getattr(carried_schema, "tool", None),
        )
        if attached is not None:
            return attached
    same_intent = carried_schema is not None and schema.intent == carried_schema.intent
    create_cont = (
        carried_schema is not None
        and _is_create_family_continuation(carried_schema, tool)
    )
    if same_intent:
        collected, asked = dict(carried_collected or {}), carried_asked
        # Weather: a new message that names a place or "my location" must override
        # the previous city — same_intent used to keep Sweden forever.
        if schema.tool in _WEATHER_TOOLS:
            seeded = _seed_from_router(message, tool, schema)
            new_loc = (seeded or {}).get("location")
            if new_loc:
                collected["location"] = new_loc
            elif location_mod.message_wants_current_location(message):
                collected["location"] = "my location"
    elif create_cont:
        schema, collected = _apply_create_family_continuation(
            carried_schema, dict(carried_collected or {}), tool, message,
        )
        asked = list(carried_asked or [])
        log.info(
            "[Orchestrator] route create-family keep intent=%s slots=%s",
            getattr(schema, "intent", None), sorted(collected.keys()),
        )
    else:
        collected, asked = {}, []
        if schema.extractor not in ("calendar", "none"):
            collected = _seed_from_router(message, tool, schema)
        if schema.tool in _RESOLVE_TOOLS:
            collected = calendar_flow.seed_from_calendar_context(
                collected, calendar_context, schema.tool,
            )
    return schema, collected, asked


def _live_get_event(user, tool: str, event_id: str | None, calendar_id: str | None) -> dict | None:
    """A best-effort live read of one event for before/after change diffing.
    Returns the normalized event or ``None`` (no id / read failure)."""
    if not event_id:
        return None
    get_tool = "outlook_calendar_get_event" if tool.startswith("outlook_") else "calendar_get_event"
    try:
        live = tool_registry.run_read(
            user, get_tool, {"event_id": event_id, "calendar_id": calendar_id or "primary"})
    except Exception:  # noqa: BLE001 — a diff snapshot is best-effort
        return None
    return live if live and live.get("id") else None


_BULK_COMPLETE_TOOLS = frozenset({
    "tasks_complete_task", "microsoft_todo_complete_task",
})


def run_task_complete_writes(user, tool: str, params: dict | None, confirmed: bool = False) -> dict:
    """Execute one or many task-complete writes.

    Bulk "mark everything as done" rides ``task_ids`` on the payload; each id is
    completed via the normal single-task connector path. Non-bulk calls pass
    through to ``execution_policy.run`` unchanged.
    """
    params = dict(params or {})
    task_ids = params.get("task_ids") if tool in _BULK_COMPLETE_TOOLS else None
    if not (isinstance(task_ids, list) and task_ids and (params.get("complete_all") or len(task_ids) > 1)):
        clean = {k: v for k, v in params.items() if k not in ("task_ids", "complete_all", "count")}
        return execution_policy.run(user, tool, clean, confirmed=confirmed)

    completed = []
    errors = []
    list_id = params.get("task_list_id") or "@default"
    for tid in task_ids:
        if not tid:
            continue
        one = {"task_id": tid, "task_list_id": list_id}
        try:
            execution_policy.run(user, tool, one, confirmed=confirmed)
            completed.append(tid)
        except Exception as exc:  # noqa: BLE001 — keep going; report partial
            log.warning("collect: bulk complete failed for %s: %s", tid, exc)
            errors.append(str(getattr(exc, "message", exc) or exc))
    return {
        "mode": "write",
        "tool": tool,
        "executed": True,
        "result": {
            "status": "completed",
            "completed_count": len(completed),
            "failed_count": len(errors),
            "task_ids": completed,
        },
    }


def _execute_write_now(user, schema, payload: dict, collected: dict, calendar_context: dict) -> dict:
    """Run a fully-collected WRITE against the live service and build the executed
    response — a structured success card plus the prose summary, with the affected
    event recorded in conversation memory so the next turn can act on it ("move
    it"). Because the frontend used to trigger this via a second ``/approve`` call,
    doing it here makes the assistant persist the action itself and return the
    result in one turn.

    On a hard failure returns an ``executed: False`` error reply (never a raw 500).
    Idempotency: like the old ``/approve``, a retried turn could double-create —
    a client idempotency key is the intended follow-up, out of scope here.
    """
    # Snapshot the event BEFORE an update/cancel so we can diff what changed
    # (falls back to the remembered event when the live read fails). Captured
    # pre-dispatch because after a cancel the event is gone.
    before_event = None
    if schema.tool in _RESOLVE_TOOLS:
        before_event = _live_get_event(
            user, schema.tool,
            payload.get("event_id") or collected.get("event_id"),
            payload.get("calendar_id") or collected.get("calendar_id"),
        ) or event_resolution.single_referenced_event(calendar_context)

    attempts = 0
    error_message = None
    outcome = None
    while True:
        attempts += 1
        try:
            outcome = run_task_complete_writes(user, schema.tool, payload, confirmed=True)
            break
        except UpstreamServiceError as exc:
            # Mirror the orchestrator's one-retry-on-transient-upstream pattern
            # (orchestrator/engine.py) before giving up.
            if attempts < 2:
                continue
            error_message = getattr(exc, "message", str(exc))
        except IntegrationError as exc:
            error_message = getattr(exc, "message", str(exc))
        except Exception:  # noqa: BLE001 — a connector bug must not 500 the chat turn
            log.exception("collect: execute failed for %s", schema.tool)
            error_message = "Something went wrong applying that. Please try again."
        break

    if outcome is None:
        return {
            "complete": True, "executed": False, "reply": "execute_error",
            "message": error_message or "Something went wrong applying that.",
            "missing_fields": [], "questions": [],
            "state": _build_state(schema.intent, collected, [], calendar_context),
        }

    result = outcome.get("result")
    # Record the affected event into conversation memory (same call /approve makes)
    # so "move it"/"delete it" resolves the just-created event by reference.
    chat_state = calendar_flow.enrich_execute_response(
        schema.tool, payload, result, {"calendar_context": calendar_context},
    )
    ctx = (chat_state or {}).get("calendar_context") or dict(calendar_context or {})

    # Remember the most recently created task so a follow-up "set reminder for
    # 5pm" binds to the task instead of spawning a calendar event.
    if schema.tool in ("tasks_create_task", "microsoft_todo_create_task") and result:
        ctx["last_created_task"] = {
            "id": result.get("task_id") or result.get("id"),
            "title": result.get("title") or payload.get("title"),
            "task_list_id": result.get("task_list_id") or payload.get("task_list_id") or "@default",
            "service": "microsoft_todo" if "todo" in schema.tool else "tasks",
        }
        chat_state = {"calendar_context": ctx}
    if schema.tool in ("tasks_complete_task", "microsoft_todo_complete_task") and (
        payload.get("complete_all") or payload.get("task_ids")
    ):
        ctx.pop("last_incomplete_tasks", None)
        chat_state = {"calendar_context": ctx}

    # For an update/cancel, replace the terse summary with a full change summary
    # (what changed + current/deleted event details), and remember the before/
    # after snapshot so "what did you change?" answers from it without re-running
    # an update. The AFTER is re-read live so the diff reflects what the provider
    # actually stored (correct times/roster), never a re-parsed display string.
    summary = action_summary.describe(schema.intent, payload, result)
    after_event = None
    if schema.intent == "update_calendar_event":
        after_event = _live_get_event(
            user, schema.tool,
            (result or {}).get("event_id") or payload.get("event_id"),
            (result or {}).get("calendar_id") or payload.get("calendar_id"),
        ) or result
        summary = action_summary.update_reply(before_event, after_event)
        ctx["last_change"] = {"before": before_event, "after": after_event}
    elif schema.intent == "cancel_calendar_event":
        summary = action_summary.delete_reply(before_event)
        ctx["last_change"] = {"before": before_event, "after": None}

    # Epic E3 travel enrichment — never for people-meetings (Meet / attendees /
    # create_meeting). Maps must not run as part of meeting creation.
    travel_enrichment = None
    _people_meeting = (
        schema.intent == "create_meeting"
        or schema.tool in ("meet_create_meeting", "outlook_calendar_create_meeting")
        or bool(payload.get("attendees") or collected.get("attendees"))
    )
    if (
        schema.tool in destination_travel.CALENDAR_TRAVEL_ENRICH_TOOLS
        and not _people_meeting
    ):
        enrich_payload = dict(payload or {})
        # Prefer live after-state times/location when we already re-read them.
        if isinstance(after_event, dict):
            if after_event.get("start_time") or after_event.get("start"):
                enrich_payload["start"] = after_event.get("start_time") or after_event.get("start")
            if after_event.get("location"):
                enrich_payload["location"] = after_event.get("location")
            if after_event.get("title") or after_event.get("summary"):
                enrich_payload["title"] = after_event.get("title") or after_event.get("summary")
        try:
            travel_enrichment = destination_travel.enrich_after_calendar_write(
                user, tool=schema.tool, payload=enrich_payload, result=result,
            )
        except Exception:  # noqa: BLE001 — enrichment must never fail the write
            log.exception("collect: travel enrichment failed for %s", schema.tool)
            travel_enrichment = None
        if travel_enrichment and travel_enrichment.get("travel"):
            ctx["last_travel"] = travel_enrichment["travel"]
            tip = travel_enrichment.get("summary")
            if tip and tip not in (summary or ""):
                summary = f"{summary}\n\n{tip}" if summary else tip
        elif travel_enrichment and travel_enrichment.get("status") in (
            "needs_place_selection", "needs_title_clarification",
        ):
            pending = travel_enrichment.get("pending")
            if pending:
                ctx[destination_travel.PENDING_KEY] = pending
            place_msg = travel_enrichment.get("message") or travel_enrichment.get("ask") or ""
            combined = f"{summary}\n\n{place_msg}".strip() if summary else place_msg
            # matched=False so the chat UI shows the clarifier; calendar write
            # already succeeded (executed=True).
            return {
                "matched": False,
                "complete": True,
                "executed": True,
                "reply": travel_enrichment.get("reply") or destination_travel.STAGE_PLACE_SELECTION,
                "message": combined,
                "ask": place_msg,
                "summary": summary,
                "result": result,
                "success": action_summary.success(schema.intent, payload, result),
                "places": travel_enrichment.get("places"),
                "suggestions": travel_enrichment.get("suggestions") or [],
                "missing_fields": [],
                "questions": [],
                "state": calendar_flow.state_with_calendar_context(
                    None, {}, [], ctx,
                ) if ctx else (
                    chat_state or _build_state(schema.intent, collected, [], calendar_context)
                ),
            }

    # Meeting create succeeded — terminate workflow session; no leftover pending
    # invite state. Place-like calendar creates (no attendees) may still carry travel.
    if _people_meeting:
        meeting_workflow.clear_session(ctx)
        meeting_workflow.clear_session(calendar_context)

    out = {
        "complete": True,
        "executed": True,
        "reply": "executed",
        "message": summary or "Done.",
        "result": result,
        "summary": summary,
        "success": action_summary.success(schema.intent, payload, result),
        "missing_fields": [],
        "questions": [],
        "state": {"calendar_context": ctx} if ctx else (
            chat_state or _build_state(schema.intent, collected, [], calendar_context)
        ),
    }
    if travel_enrichment and travel_enrichment.get("travel"):
        out["travel"] = travel_enrichment["travel"]
        out["suggestions"] = travel_enrichment.get("suggestions") or []
    if _people_meeting:
        out["suggestions"] = []
    return out


def _collect_impl(user, config, message: str, state: dict | None, now: datetime | None = None,
                  conversation_id: str | None = None, user_location: dict | None = None,
                  attachment_ids: list | None = None, timezone: str | None = None,
                  client_ip: str | None = None,
                  on_chunk: Callable[[str], None] | None = None,
                  trace: pipeline_trace.PipelineTrace | None = None) -> dict:
    message = (message or "").strip()
    now = now or _now(config, timezone)
    state = state or {}
    # Hard refuse prompt-injection / token-exfil before any tool routing.
    if _is_prompt_injection(message):
        return _injection_refuse_reply(user, message)
    # Recover a pending confirmation the client dropped: if this turn carries no
    # in-progress state but the user is answering a confirm prompt ("yes", "no", a
    # number, an email), reload the confirmation stashed server-side so the
    # workflow resumes instead of dead-ending. Guarded to confirm-shaped answers
    # so a genuinely new command still starts fresh.
    if not state.get("intent") and _looks_like_confirm_answer(message):
        recovered = _recall_pending_confirm(conversation_id)
        if recovered:
            state = recovered
    user_location = location_mod.normalize_user_location(user_location)
    # Fall back to the last live location the device pinged so we never ask
    # "where are you?" when we already know — but only if that fix is fresh
    # (<=15min old, location_service.is_fresh): a fix from hours/days ago is
    # stale enough that silently presenting it as "here" would mislead the
    # user (e.g. answering "where am I" with wherever they were yesterday).
    # A stale/missing fix just leaves us with no location, so the caller
    # prompts for permission instead. Best-effort: a lookup failure is the
    # same as no location, never an error.
    if user_location is None:
        try:
            from app.services import location_service
            stored = location_service.get_latest(user)
            if location_service.is_fresh(stored):
                user_location = {"lat": stored.lat, "lng": stored.lng}
        except Exception:  # noqa: BLE001 - location fallback must never break a turn
            pass
    calendar_context = calendar_flow.calendar_context_from_state(state)
    # Backfill event memory the client didn't round-trip. After a terminal
    # executed-write turn the frontend drops `state`, so the just-created event
    # would otherwise be lost; the server-side stash restores it. The client's
    # own `state.calendar_context` always WINS (it's the freshest) — we only add
    # slots it's missing, so an in-progress turn is never overwritten by a stale
    # stash.
    _stashed_ctx = _recall_calendar_context(conversation_id)
    if _stashed_ctx:
        for _k in _CALENDAR_MEMORY_KEYS:
            if _k not in calendar_context and _stashed_ctx.get(_k):
                calendar_context[_k] = _stashed_ctx[_k]

    # Location capability question — explain availability; never invent GPS or
    # loop on "which city?" / reverse-geocode.
    if location_mod.is_location_detect_question(message):
        has_fix = bool(user_location)
        msg = _LOCATION_DETECT_EXPLAIN
        if has_fix:
            msg = (
                "Yes — I have a recent device location I can use for weather and "
                "directions. Ask for the weather (or say \"near me\") and I'll use it."
            )
        return {
            "matched": False, "reply": "location_capability",
            "message": msg,
            "state": calendar_flow.state_with_calendar_context(None, {}, [], calendar_context),
        }

    # Weather follow-up with no weather keyword ("How about tomorrow?") — reuse
    # active_weather_location instead of falling through to smalltalk.
    _location_repair = calendar_context.get("pending_location_repair")
    _active_wx = calendar_context.get("active_weather_location")
    if location_mod.is_weather_followup(message) and _active_wx:
        # Prefer conversation memory; fall back to carried weather location.
        _wx_intents = ("weather_current", "weather_hourly", "weather_forecast")
        carried_loc = (state.get("collected") or {}).get("location") if state.get("intent") in _wx_intents else None
        _wx_intent = location_mod.weather_tool_for(message) or "weather_current"
        state = {
            "intent": _wx_intent,
            "collected": {"location": carried_loc or _active_wx},
            "asked": [],
            "calendar_context": calendar_context,
        }

    # Per-conversation context (empty when no conversation_id / no history).
    # Scoped to (user, conversation_id) so nothing leaks between conversations.
    history_messages = conversation_context.load_recent_messages(user, conversation_id)
    history_text = conversation_context.build_history_text(history_messages)
    # A reference like "the PDF I uploaded earlier" resolves regardless of
    # whether the turn maps to a tool, so it's surfaced on every reply.
    referenced = conversation_context.resolve_referenced_attachment(message, user, conversation_id)

    # Files the composer attached to THIS message take priority: resolved by id,
    # not by hint words. If the user attached a file and is asking about its
    # contents ("what is it saying", "read this"), answer about the file instead
    # of letting the vague question fall through to an unrelated tool like mail
    # search.
    attached_objs = conversation_context.attachment_objects_by_ids(user, attachment_ids)
    if attached_objs:
        referenced = attached_objs[0].to_public_dict()
    if attached_objs and _is_attachment_content_question(message):
        # Read only the file(s) attached to THIS message with the multimodal
        # model — never files from earlier turns. Each message carries its own
        # attachments (ChatGPT-like); cross-turn access is by explicit reference
        # (attachment_query_target below) and, later, semantic retrieval — not by
        # silently re-sending old uploads. Falls back to an honest note if vision
        # is unavailable or fails, so the turn never dead-ends.
        row = attached_objs[0]
        answer = None
        if vision.is_enabled(config):
            images = [(a.file_path, a.content_type) for a in attached_objs]
            answer = _run_vision(config, images, message, history_text, on_chunk)
        if answer:
            return {"matched": False, "reply": "attachment_answer",
                    "message": answer, "referenced_attachment": referenced}
        return {"matched": False, "reply": "attachment_unreadable",
                "message": _attachment_unreadable_message(referenced),
                "referenced_attachment": referenced}

    # A follow-up about a Gmail result already shown THIS conversation ("open
    # the latest one", "what are the notes?", "summarise the attachment")
    # resolves from server-side conversation memory instead of re-asking which
    # email is meant -- mirrors the attachment-reference handling just above,
    # but for email (which isn't stored locally, so it can't use the same
    # DB-backed `recent_attachments` lookup). Skipped when THIS message
    # attached its own new file (handled above) so a fresh upload always wins.
    if not attached_objs:
        email_ctx = _recall_email_context(conversation_id)
        calendar_ctx_early = _recall_calendar_context(conversation_id) or {}

        # PR3: classify follow-up when V2 on (drives metrics + shadow); never
        # sole-gates the legacy short-circuit — email cache path stays authoritative.
        if conversation_state.routing_v2_enabled(config):
            has_email = bool((email_ctx or {}).get("results"))
            has_cal = bool(
                calendar_followup.events_from_calendar_context(calendar_ctx_early)
            )
            active_src = (
                "gmail" if has_email else ("calendar" if has_cal else None)
            )
            decision = follow_up_classifier.classify(
                message,
                active_source=active_src,
                has_active_result_set=has_email or has_cal,
            )
            conversation_state.log_tool_decision(conversation_state.ToolDecision(
                intent=decision.intent,
                source=decision.source_hint,
                why_tool_required=decision.reason,
            ))

        # PR6: email → calendar (explicit workflow). Seed create HITL; no invented times.
        if email_calendar_bridge.is_email_to_calendar_ask(message) and email_ctx:
            source = email_calendar_bridge.resolve_source_email(message, email_ctx)
            if source is None:
                context_metrics.incr("context.clarification", kind="email_to_calendar")
                msg = email_calendar_bridge.ambiguity_message(email_ctx)
                return {
                    "matched": False, "reply": "clarify_email_for_calendar",
                    "message": msg, "referenced_attachment": referenced,
                }
            collected, cal_ctx, ask = email_calendar_bridge.seed_create_event_state(
                source, calendar_context=calendar_ctx_early,
            )
            context_metrics.incr(
                "context.email_to_calendar",
                message_id=collected.get("source_email_id"),
            )
            env = email_calendar_bridge.build_collect_envelope(
                collected=collected, calendar_context=cal_ctx, ask=ask,
                referenced=referenced,
            )
            if conversation_id:
                try:
                    _remember_calendar_context(conversation_id, cal_ctx)
                except Exception:  # noqa: BLE001
                    pass
            return env

        # Analytical / correction / refinement / show-more over activeEmailResults:
        # reuse the remembered set — never rebuild a keyword search from
        # conversational filler ("deal", "important", "matter", "listed", "them").
        cached = _cached_email_followup_reply(
            config, user, message, email_ctx or {}, referenced, on_chunk,
        ) if email_ctx else None
        if cached is not None:
            context_metrics.incr("context.reuse", source="gmail")
            if conversation_state.routing_v2_enabled(config):
                follow_up_classifier.shadow_compare(
                    follow_up_classifier.classify(
                        message, active_source="gmail", has_active_result_set=True,
                    ),
                    follow_up_classifier.legacy_route_label(used_email_cache=True),
                    config=config,
                )
            return cached
        prior_email = email_flow.resolve_referenced_email(message, email_ctx)
        if prior_email and prior_email.get("message_id"):
            answer = email_flow.answer_with_content(config, user, message, prior_email["message_id"])
            if not answer:
                # Fetch body by message_id when cache is metadata-only; never
                # fall through into a fresh Gmail search for the same item.
                sender = prior_email.get("from") or "Unknown sender"
                subject = (prior_email.get("subject") or "(no subject)").strip()
                snippet = email_flow.body_snippet_for_message(user, prior_email["message_id"])
                if snippet:
                    answer = f"From {sender} — {subject}\n\n{snippet}"
                else:
                    answer = f"That's the email from {sender}: {subject}."
            context_metrics.incr("context.reuse", source="gmail", kind="inspection")
            return {"matched": False, "reply": "email_reply", "message": answer,
                    "referenced_attachment": referenced}

        # PR4: calendar list analysis / show-more over last_search_results.
        cal_events = calendar_followup.events_from_calendar_context(calendar_ctx_early)
        if cal_events and calendar_followup.is_show_more_events(message):
            context_metrics.incr("context.reuse", source="calendar", kind="pagination")
            return {
                "matched": False, "reply": "calendar_result",
                "message": calendar_followup.pagination_honesty(len(cal_events)),
                "referenced_attachment": referenced,
            }
        if cal_events and calendar_followup.is_analytical_calendar_followup(message):
            answer = calendar_followup.analyze_cached_events(message, cal_events)
            context_metrics.incr("context.reuse", source="calendar", kind="analysis")
            if on_chunk is not None:
                for word in answer.split(" "):
                    on_chunk(word + " ")
            return {
                "matched": False, "reply": "calendar_result", "message": answer,
                "referenced_attachment": referenced,
            }

    carried_schema = intent_schemas.for_intent(state["intent"]) if state.get("intent") else None
    carried_collected = dict(state.get("collected") or {})

    # Resume a pending action stashed when the user switched topics ("continue
    # the dinner event"). Rehydrate the saved intent/collected so we pick up
    # where we left off instead of restarting. Only when the client isn't
    # already carrying that same in-progress action forward.
    _pending = _recall_pending_action(conversation_id)
    # Never resume over a still-in-progress DIFFERENT action: only when there is
    # no live incomplete collection this turn (a completed/terminal carried
    # state, or none at all). Otherwise "finish this" mid-setup could clobber the
    # active action with a stale stash of another intent.
    _carried_incomplete = carried_schema is not None and not carried_schema.is_complete(carried_collected)
    _resumable_pending = bool(
        _pending
        and not _carried_incomplete
        and (carried_schema is None or carried_schema.intent != _pending.get("intent"))
    )
    # Resume the paused write when the user explicitly asks ("continue the
    # dinner") OR — automatically — when this turn carries NO new command, i.e.
    # it's a bare answer ("2 hours", "tomorrow") that continues the paused
    # action after an interrupting read. Confirm-shaped replies ("yes", "add it",
    # "do it", "okay") always resolve against the pending action — never
    # reclassify. A message that IS a fresh command (detects a tool) starts
    # fresh and leaves the stash for a later "continue".
    _auto_resume = False
    if _resumable_pending:
        if _RESUME_RE.search(message) or _looks_like_confirm_answer(message):
            _auto_resume = True
        elif reasoning.looks_like_unrelated_chat(message):
            # Out-of-domain while a write is stashed — answer offtopic and leave
            # the stash intact (never auto-resume into the paused meeting).
            chat = smalltalk.reply(message)
            return {
                "matched": False,
                "reply": chat["kind"],
                "message": chat["message"],
                "referenced_attachment": referenced,
            }
        elif not confirmation.is_cancellation(message) and _detect_tool(
                config, message, history=history_text, now=now) is None:
            _auto_resume = True
    if _auto_resume:
        _resumed_schema = intent_schemas.for_intent(_pending.get("intent"))
        if _resumed_schema is not None:
            carried_schema = _resumed_schema
            carried_collected = dict(_pending.get("collected") or {})
            state = {
                **state,
                "intent": _pending.get("intent"),
                "collected": carried_collected,
                "asked": list(_pending.get("asked") or []),
            }
            _clear_pending_action(conversation_id)

    carried_complete = bool(carried_schema and carried_schema.is_complete(carried_collected))

    # A mutating calendar action awaiting a card tap resumes directly on its
    # carried intent once the client sends back the chosen event_id — the follow
    # up "message" may be trivial ("that one"), so never re-detect the tool here.
    resuming_resolution = bool(
        carried_schema
        and carried_schema.intent in _RESOLVE_INTENTS
        and carried_collected.get("event_id")
    )
    # A create-event request TALO paused on a scheduling-conflict prompt (see
    # conflict_check) is schema-complete already -- that's *why* it paused --
    # so without this it would look like a brand-new message next turn and
    # re-detect the tool instead of resolving as an answer to "schedule it
    # anyway?" etc.
    pending_conflict = calendar_context.get("pending_conflict")
    resuming_conflict = bool(
        carried_schema and pending_conflict
        and carried_schema.intent == pending_conflict.get("intent")
    )
    # A "Google or Microsoft?" prompt (see `_route_by_connection` below) has no
    # schema/intent yet -- that's *why* it asked -- so it can't be tracked via
    # `carried_schema` like the other resumptions above; `pending_provider`
    # (stashed on `calendar_context`) is its own minimal state instead.
    pending_provider = calendar_context.get("pending_provider")
    resuming_provider = bool(pending_provider and not carried_schema)
    # A contact update/delete that paused on "which Rizwan?" (see
    # `_contact_write_answer`) likewise has no schema — resume the write when the
    # user picks a candidate instead of re-detecting the tool (which used to
    # flip a ``user@gmail.com`` pick into a Gmail search).
    pending_contact_write = calendar_context.get("pending_contact_write")
    resuming_contact_write = bool(pending_contact_write and not carried_schema)
    pending_phone_lookup = calendar_context.get(PENDING_PHONE_LOOKUP)
    resuming_phone_lookup = bool(pending_phone_lookup and not carried_schema)
    # An "is this who you meant?" / numbered-candidate prompt for a meeting
    # invite (see attendee_resolution.py) is schema-complete already -- that's
    # *why* it paused, same reasoning as pending_conflict above -- so it needs
    # its own resumption flag rather than falling through as a fresh message.
    pending_attendee_confirm = calendar_context.get("pending_attendee_confirm")
    resuming_attendee_confirm = bool(
        carried_schema and pending_attendee_confirm
        and carried_schema.intent == pending_attendee_confirm.get("intent")
    )
    # A "what's their email address?" prompt raised when a name resolved to zero
    # known addresses (see _gate_write_attendees / build_email_prompt). Same
    # schema-complete-already reasoning as pending_attendee_confirm, so it gets
    # its own resumption flag.
    pending_attendee_email = calendar_context.get("pending_attendee_email")
    resuming_attendee_email = bool(
        carried_schema and pending_attendee_email
        and carried_schema.intent == pending_attendee_email.get("intent")
    )
    # A "this / following / series" prompt for deleting a recurring event (see
    # the resolved-event block below). Schema-complete already — that's why it
    # paused — so it needs its own resumption flag, mirroring pending_conflict.
    pending_delete_scope = calendar_context.get("pending_delete_scope")
    resuming_delete_scope = bool(
        carried_schema and pending_delete_scope
        and carried_schema.intent == pending_delete_scope.get("intent")
    )
    # Destination-aware travel: place confirm / selection / event attach.
    pending_destination = calendar_context.get(destination_travel.PENDING_KEY)
    resuming_destination = bool(pending_destination)
    mid_collection = bool(
        carried_schema
        and (not carried_complete or resuming_resolution or resuming_conflict
             or resuming_attendee_confirm or resuming_attendee_email or resuming_delete_scope)
    )

    # Email→calendar HITL: user rejects "from that email" or starts an explicit
    # fresh create — drop the email seed before classify_turn treats "No,…" as a
    # slot correction (which would keep the email subject as title).
    if (
        mid_collection
        and carried_schema
        and carried_schema.intent == "create_calendar_event"
        and email_calendar_bridge.should_abandon_email_calendar_bridge(
            message,
            collected=carried_collected,
            calendar_context=calendar_context,
        )
    ):
        context_metrics.incr("context.email_to_calendar", outcome="abandoned")
        _, calendar_context = email_calendar_bridge.clear_email_calendar_seed(
            carried_collected, calendar_context,
        )
        _remember_pending_action(
            conversation_id, carried_schema.intent, carried_collected,
            list(state.get("asked") or []),
        )
        _clear_pending_confirm(conversation_id)
        carried_schema, carried_collected = None, {}
        mid_collection = False
        if conversation_id:
            try:
                _remember_calendar_context(conversation_id, calendar_context)
            except Exception:  # noqa: BLE001
                pass

    # Conversation decision layer: re-evaluate every message before cancel /
    # resume / tool routing. Classifies only — existing handlers still execute.
    if resuming_conflict:
        _pending_prompt = "conflict"
    elif resuming_attendee_confirm:
        _pending_prompt = "attendee_confirm"
    elif resuming_attendee_email:
        _pending_prompt = "attendee_email"
    elif resuming_delete_scope:
        _pending_prompt = "delete_scope"
    elif resuming_provider:
        _pending_prompt = "provider"
    elif resuming_destination:
        _pending_prompt = "destination"
    elif resuming_phone_lookup:
        _pending_prompt = "phone"
    elif resuming_contact_write:
        _pending_prompt = "contact_write"
    else:
        _pending_prompt = None
    _has_active_entity = bool(
        event_resolution.single_referenced_event(calendar_context)
        or calendar_context.get("last_created_event")
        or calendar_context.get("last_updated_event")
        or calendar_context.get("last_selected_task")
        or calendar_context.get("last_contact")
    )
    _turn = reasoning.classify_turn(
        config, message,
        mid_collection=mid_collection,
        pending_prompt=_pending_prompt,
        intent=(carried_schema.intent if carried_schema else None),
        collected=carried_collected,
        asked=list(state.get("asked") or []),
        history=history_text,
        now=now,
        has_active_entity=_has_active_entity,
    )
    _turn_decision = _turn["decision"]
    _turn_verdict = _turn.get("verdict")

    # CANCEL — tear down before any tool routing (replaces the old cancellation if).
    if _turn_decision == reasoning.CANCEL and (
        mid_collection or resuming_provider or resuming_contact_write
        or resuming_destination or resuming_phone_lookup
    ):
        return _cancel_pending_workflow(conversation_id, calendar_context, referenced)

    # OUT_OF_SCOPE mid-collection — answer offtopic; never re-ask the pending slot.
    if (
        _turn_decision == reasoning.OUT_OF_SCOPE
        and mid_collection
        and carried_schema is not None
    ):
        return _offtopic_while_pending(
            message, conversation_id, carried_schema, carried_collected,
            list(state.get("asked") or []), calendar_context, referenced,
        )

    # NEW_REQUEST / GENERAL_QUERY against a structured micro-prompt: drop that
    # prompt so resume handlers below do not trap the new request.
    if _turn_decision in (reasoning.NEW_REQUEST, reasoning.GENERAL_QUERY) and _pending_prompt:
        if _pending_prompt == "conflict":
            calendar_context.pop("pending_conflict", None)
            resuming_conflict = False
        elif _pending_prompt == "attendee_confirm":
            calendar_context.pop("pending_attendee_confirm", None)
            resuming_attendee_confirm = False
        elif _pending_prompt == "attendee_email":
            calendar_context.pop("pending_attendee_email", None)
            calendar_context.pop("_attendee_name_queue", None)
            resuming_attendee_email = False
        elif _pending_prompt == "delete_scope":
            calendar_context.pop("pending_delete_scope", None)
            resuming_delete_scope = False
        elif _pending_prompt == "provider":
            calendar_context.pop("pending_provider", None)
            resuming_provider = False
        elif _pending_prompt == "destination":
            calendar_context.pop(destination_travel.PENDING_KEY, None)
            resuming_destination = False
        elif _pending_prompt == "phone":
            calendar_context.pop(PENDING_PHONE_LOOKUP, None)
            resuming_phone_lookup = False
        elif _pending_prompt == "contact_write":
            calendar_context.pop("pending_contact_write", None)
            resuming_contact_write = False
        # A clear new task abandons the incomplete workflow (stash for "continue")
        # and forces fresh tool routing — otherwise an incomplete create still
        # counts as mid_collection and can re-ask / mis-extract the new message
        # as a slot answer (QA MAP-001: Maps prompt re-surfaced Meet confirm).
        if _turn_decision == reasoning.NEW_REQUEST and carried_schema is not None:
            _remember_pending_action(
                conversation_id, carried_schema.intent, carried_collected,
                list(state.get("asked") or []),
            )
            _clear_pending_confirm(conversation_id)
            carried_schema, carried_collected = None, {}
            mid_collection = False
        else:
            mid_collection = bool(
                carried_schema
                and (not carried_complete or resuming_resolution or resuming_conflict
                     or resuming_attendee_confirm or resuming_attendee_email or resuming_delete_scope)
            )

    # Resume destination-aware travel before any other routing so "yes" / "2"
    # answer the place/event prompt instead of starting a new tool.
    if resuming_destination:
        dest_resume = _resume_destination_travel(
            user, message, calendar_context, referenced, now, now.tzinfo,
            carried_collected=carried_collected,
        )
        if dest_resume is not None:
            return dest_resume
        # Affirmation / short reply that didn't match — re-prompt rather than
        # dropping the pending destination flow.
        if _looks_like_confirm_answer(message) or destination_travel.is_decline_attach(message):
            stage = (pending_destination or {}).get("stage")
            cands = (pending_destination or {}).get("candidates") or []
            if stage == destination_travel.STAGE_PLACE_CONFIRM and cands:
                return _destination_travel_reply(
                    calendar_context,
                    destination_travel.build_place_confirm(cands[0], pending_destination.get("query") or ""),
                    referenced,
                )
            if stage == destination_travel.STAGE_PLACE_SELECTION and cands:
                return _destination_travel_reply(
                    calendar_context,
                    destination_travel.build_place_selection(cands, pending_destination.get("query") or ""),
                    referenced,
                )
            if stage == destination_travel.STAGE_EVENT_CONFIRM:
                evs = (pending_destination or {}).get("candidate_events") or []
                place = (pending_destination or {}).get("chosen_place") or (cands[0] if cands else None)
                if evs and place:
                    return _destination_travel_reply(
                        calendar_context,
                        destination_travel.build_event_location_confirm(evs[0], place, tzinfo=now.tzinfo),
                        referenced,
                    )
            if stage == destination_travel.STAGE_TITLE_MEANING:
                return _destination_travel_reply(
                    calendar_context,
                    destination_travel.build_title_meaning_clarification(
                        (pending_destination or {}).get("event") or {},
                        (pending_destination or {}).get("label") or "",
                    ),
                    referenced,
                )

    # READ-ONLY event questions must NEVER invoke an update. "What did you
    # change?"/"what are the updated timings?"/"show me the event details" are
    # answered here — from the remembered before/after snapshot, or a live read
    # of the current event — pre-empting update classification, mid-collection
    # capture, and auto-resume. Only fires when there's an event to talk about.
    _last_change = calendar_context.get("last_change")
    if event_resolution.single_referenced_event(calendar_context) or _last_change:
        if is_change_query(message):
            if isinstance(_last_change, dict):
                return {"matched": False, "reply": "event_changes",
                        "message": action_summary.change_answer(
                            _last_change.get("before"), _last_change.get("after")),
                        "referenced_attachment": referenced}
            details = _read_event_details(user, calendar_context)
            if details:
                return {"matched": False, "reply": "event_details",
                        "message": "No changes have been made to this event since it "
                                   "was created.\n\nCurrent event:\n" + details,
                        "referenced_attachment": referenced}
        elif is_event_detail_query(message):
            details = _read_event_details(user, calendar_context)
            if details:
                return {"matched": False, "reply": "event_details",
                        "message": details, "referenced_attachment": referenced}

    # Bulk mail writes (mark-all-read / archive-all) are unsupported — refuse
    # before list_unread / LLM can re-dump the same inbox. Tasks bulk-complete
    # is claimed inside _detect_tool instead.
    if not mid_collection and not resuming_provider and not resuming_contact_write:
        if _should_refuse_bulk_mail(message, history_text, conversation_id):
            return _mail_bulk_unsupported_reply(referenced)

    # If the user is asking about a file they uploaded (e.g. "what's in this?"),
    # read it with Gemini and answer — instead of falling through to intent
    # routing, which would misfire (a content question isn't a Gmail search).
    # Skipped while mid-way through collecting details for another action.
    if not mid_collection and not resuming_provider and not resuming_contact_write:
        target = conversation_context.attachment_query_target(message, user, conversation_id)
        if target is not None:
            reply = attachment_qa.answer(config, target, message, history=history_text)
            return {
                "matched": False,
                "reply": "attachment",
                "message": reply or attachment_qa.unavailable_message(target),
                "referenced_attachment": target.to_public_dict(),
            }

    if resuming_contact_write:
        resumed = _resume_contact_write(
            user, message, pending_contact_write, calendar_context, referenced, on_chunk,
        )
        if resumed is not None:
            return resumed
        # Not a pick — fall through as a fresh turn (pending already cleared).
        resuming_contact_write = False

    if resuming_phone_lookup:
        resumed = _resume_phone_lookup(
            user, message, calendar_context, referenced, on_chunk,
        )
        if resumed is not None:
            return resumed
        resuming_phone_lookup = False

    if resuming_provider:
        cue = _provider_cue(message)
        if cue is None:
            # Not an answer to the prompt at all (e.g. a brand new, unrelated
            # request) -- drop the stale question and let normal routing below
            # treat this message as fresh, exactly like `resuming_conflict` does.
            calendar_context.pop("pending_provider", None)
            resuming_provider = False
        else:
            base_tool = pending_provider.get("tool")
            original_message = pending_provider.get("message") or message
            entry = _TWIN_BY_TOOL.get(base_tool)
            # Use the IntentSchema's mode, not tool_registry.get_spec(base_tool)
            # -- gmail_send_message has no registered capability any more
            # (Gmail is read-only), so get_spec returns None for it and would
            # silently fall through as if this were a safe read twin instead
            # of re-asking for a single provider before a write.
            base_schema = intent_schemas.for_tool(base_tool) if base_tool else None
            if cue == "both" and entry and base_schema and base_schema.mode != "read":
                # Can't safely duplicate a write (send/create) across both
                # accounts -- ask again, this time only for a single provider.
                calendar_context["pending_provider"] = {"tool": base_tool, "message": original_message}
                return {
                    "matched": False, "reply": "clarify_provider",
                    "message": "I can't send or create on both accounts at once — which one "
                               "should I use, Google or Microsoft?",
                    "state": calendar_flow.state_with_calendar_context(None, {}, [], calendar_context),
                    "referenced_attachment": referenced,
                }
            calendar_context.pop("pending_provider", None)
            if cue == "both" and entry:
                calendar_context["both_providers_tool"] = base_tool
                tool = base_tool
            elif entry:
                tool = entry["microsoft"] if cue == "microsoft" else entry["google"]
                # The user just picked a provider — remember it for the rest of
                # this conversation so we never ask again.
                _remember_provider(conversation_id, cue)
            else:
                tool = base_tool
            message = original_message
            schema = intent_schemas.resolve(tool) if tool else None
            if schema is None:
                # base_tool came from a real twin, so this shouldn't happen --
                # never dead-end silently if it somehow does.
                return {"matched": False, "reply": "offtopic",
                        "message": "Sorry, I lost track of that — could you ask again?",
                        "referenced_attachment": referenced}
            collected, asked = {}, []
            if schema.extractor not in ("calendar", "none"):
                collected = _seed_from_router(message, tool, schema)
            if schema.tool in _RESOLVE_TOOLS:
                collected = calendar_flow.seed_from_calendar_context(collected, calendar_context, schema.tool)

    # A confirm/pick reply to the attendee micro-turn ("yes"/"2"/"use the second
    # one") is a chooser answer, not event content — it must never be re-extracted
    # as a field (else "yes" becomes the meeting title, or the pick reply overwrites
    # the resolved event). Set when the attendee confirm resolves below; guards the
    # field extraction further down.
    _skip_reply_extract = False
    # A bare follow-up modification of the event we're already talking about
    # ("add Jagan", "remove Nidhi") that we've resolved to an UPDATE here — the
    # attendee is parsed in the fresh branch below, so the shared tail must not
    # re-extract it from the raw text (which would rename the event).
    _follow_up_update = False

    # Location-permission repair: retry the pending weather/maps tool with
    # CURRENT_LOCATION — never re-parse "I enabled location" as a city name.
    _forced_location_resume = False
    if (
        not mid_collection
        and not resuming_provider
        and isinstance(_location_repair, dict)
        and _location_repair.get("tool")
        and (
            location_mod.is_location_repair(message)
            or location_mod.message_wants_current_location(message)
        )
    ):
        repair_schema = (
            intent_schemas.for_tool(_location_repair["tool"])
            or intent_schemas.for_intent(_location_repair.get("intent") or "")
        )
        if repair_schema is not None:
            schema = repair_schema
            collected = {"location": "my location"}
            asked = []
            _skip_reply_extract = True
            calendar_context.pop("pending_location_repair", None)
            _forced_location_resume = True
    elif (
        not mid_collection
        and not resuming_provider
        and location_mod.is_weather_followup(message)
        and (calendar_context.get("active_weather_location") or (state.get("collected") or {}).get("location"))
    ):
        # "How about tomorrow?" / "Will it rain later today?" after a weather answer.
        _wx_tool = location_mod.weather_tool_for(message) or "weather_current"
        schema = intent_schemas.for_tool(_wx_tool) or intent_schemas.for_tool("weather_current")
        loc = (
            (state.get("collected") or {}).get("location")
            or calendar_context.get("active_weather_location")
        )
        collected = {"location": loc}
        asked = []
        _skip_reply_extract = True
        _forced_location_resume = True
    elif (
        not mid_collection
        and not resuming_provider
        and (
            location_mod.is_location_affirmation(message)
            or (
                location_mod.message_wants_current_location(message)
                and calendar_context.get("active_weather_location")
            )
            or (
                location_mod.is_bare_weather_demand(message)
                and (calendar_context.get("active_weather_location") or user_location)
            )
        )
    ):
        # After weather (or a near-miss), "Exactly" / "that's my location" /
        # "use my current location" must resume weather — never maps_reverse_geocode
        # via the bare "my location" / "current location" keyword rules.
        schema = intent_schemas.for_tool("weather_current")
        if location_mod.message_wants_current_location(message) and user_location:
            collected = {"location": "my location"}
        else:
            loc = (
                calendar_context.get("active_weather_location")
                or ("my location" if user_location else None)
            )
            collected = {"location": loc} if loc else {"location": "my location"}
        asked = []
        _skip_reply_extract = True
        _forced_location_resume = True
        calendar_context["weather_clarification_resolved"] = True

    if resuming_provider or _forced_location_resume:
        pass  # schema/collected/asked already built above
    elif mid_collection:
        schema, collected, asked = carried_schema, carried_collected, list(state.get("asked") or [])
        if resuming_conflict:
            resolution = conflict_check.interpret_reply(message, pending_conflict)
            action = resolution["action"]
            if action == "cancel":
                return {
                    "matched": False, "reply": "conflict_cancelled",
                    "message": "No problem — I won't schedule that. Let me know if you'd "
                               "like to try a different time.",
                    "referenced_attachment": referenced,
                }
            if action == "proceed":
                collected["_conflict_ack"] = True
                calendar_context.pop("pending_conflict", None)
            elif action == "use_slot" and pending_conflict.get("suggested_start") and pending_conflict.get("suggested_end"):
                slot_start = datetime.fromisoformat(pending_conflict["suggested_start"])
                slot_end = datetime.fromisoformat(pending_conflict["suggested_end"])
                collected.update(conflict_check.fields_for_window(slot_start, slot_end))
                collected.pop("duration", None)
                collected["_conflict_ack"] = True
                calendar_context.pop("pending_conflict", None)
            elif action == "add_buffer" and pending_conflict.get("requested_start") and pending_conflict.get("requested_end"):
                req_start = datetime.fromisoformat(pending_conflict["requested_start"])
                req_end = datetime.fromisoformat(pending_conflict["requested_end"])
                shifted_start, shifted_end = conflict_check.shift_by_buffer(req_start, req_end)
                collected.update(conflict_check.fields_for_window(shifted_start, shifted_end))
                collected.pop("duration", None)
                collected["_conflict_ack"] = True
                calendar_context.pop("pending_conflict", None)
            else:
                # Not a recognized conflict-resolution reply -- the user's
                # latest intent always outranks a pending suggestion (see the
                # "Conversation Management" spec): check for a genuinely new,
                # unrelated request before assuming this is a same-topic
                # refinement of the paused event. A same-tool refinement
                # ("make it 6pm instead") is deliberately NOT treated as a
                # switch (`switch_tool != schema.tool` below) -- it falls
                # through exactly as before, letting normal field extraction
                # pick up whatever new info the message contains; the
                # conflict check re-runs naturally against the new time.
                calendar_context.pop("pending_conflict", None)
                switch_tool = _detect_tool(config, message, history=history_text, now=now)
                if switch_tool and switch_tool != schema.tool:
                    result = _route_detected_tool(
                        user, config, message, switch_tool, conversation_id, calendar_context,
                        carried_schema, carried_collected, list(state.get("asked") or []),
                        history_text, now, referenced, on_chunk,
                    )
                    if isinstance(result, dict):
                        return result
                    schema, collected, asked = result
                elif not (slot_filler.find_times(message) or slot_filler.resolve_date(message, now)):
                    # Same-topic reply that neither switches tools nor supplies a
                    # new time/date. It isn't a recognized yes/no and isn't a
                    # refinement, so the spec's rule "suggestions must never block
                    # the user's intent" applies: accept and create rather than
                    # re-prompting the identical conflict forever. A reply that
                    # DOES carry a new time/date falls through so normal
                    # extraction picks it up and the check re-runs on that time.
                    collected["_conflict_ack"] = True
        elif resuming_attendee_confirm:
            outcome = attendee_resolution.interpret_reply(message, pending_attendee_confirm)
            action = outcome["action"]
            if action in ("confirm", "select", "typed_email"):
                # On an UPDATE, the reply just picks a contact — don't let field
                # extraction read event content out of "yes"/"2"/"use the second
                # one" (which would corrupt the resolved event's title). Scoped to
                # update tools: a CREATE still extracts normally so it completes as
                # before (its title comes from the original request, not the pick).
                _skip_reply_extract = schema.tool in _RESOLVE_TOOLS
                # For an update, make sure the event pinned before the confirm is
                # still on `collected` so resolve_event short-circuits and we PATCH
                # the right event (not create a new one).
                for _k in ("event_id", "calendar_id", "title"):
                    if not collected.get(_k) and pending_attendee_confirm.get(_k):
                        collected[_k] = pending_attendee_confirm[_k]
                existing = list(collected.get("attendees") or [])
                email = outcome["email"]
                if email and email not in existing:
                    existing.append(email)
                collected["attendees"] = existing
                # The confirmed contact is enough to create the event — close the
                # optional "anyone else?" round so it completes and executes now,
                # rather than asking for more invitees (contact lookup is only an
                # intermediate step; title/start/end are what a meeting needs).
                collected["attendees_done"] = True
                # Remember the FINAL confirmed selection -- the candidate the user
                # actually picked ("the second one"), by its own name/email, not
                # the original search hint or the first candidate. So a later
                # "invite him too" resolves to who they really chose.
                _selected_name = next(
                    (c.get("name") for c in (pending_attendee_confirm.get("candidates") or [])
                     if c.get("email") == email),
                    pending_attendee_confirm.get("hint"),
                )
                _remember_person(calendar_context, _selected_name, email)
                # Hand any still-unresolved names back to the gate below so a
                # "add Alice and Bob" that needed both confirmed resolves Bob next.
                _queue_attendee_names(calendar_context, pending_attendee_confirm.get("remaining_names"))
                calendar_context.pop("pending_attendee_confirm", None)
            elif action == "reject":
                # "no, that's not them" -- fall back to asking for the address
                # itself (which also accepts a different name to look up), rather
                # than dead-ending. Reuses the zero-candidate email ask.
                calendar_context.pop("pending_attendee_confirm", None)
                prompt = "No problem — what's their email address? (or give me a different name)"
                calendar_context["pending_attendee_email"] = {
                    "intent": schema.intent, "hint": pending_attendee_confirm.get("hint"),
                    "prompt": prompt,
                    "event_id": collected.get("event_id"),
                    "calendar_id": collected.get("calendar_id"),
                    "title": collected.get("title"),
                    "remaining_names": pending_attendee_confirm.get("remaining_names") or [],
                }
                return {
                    "matched": False, "reply": "attendee_email",
                    "message": prompt,
                    "state": _build_state(schema.intent, collected, list(asked), calendar_context),
                    "referenced_attachment": referenced,
                }
            else:  # unclear
                # A correction that names a DIFFERENT person ("I said Jagan",
                # "no, I meant Taj", "actually Harish") must trigger a FRESH
                # search for that name -- not re-ask about the candidate we
                # already showed. The reasoning layer extracts the entity
                # ("Jagan") from the framing ("I said Jagan") BEFORE we search,
                # exactly as it does for every other slot. The corrected name is
                # queued and the pending confirm dropped, so the write gate below
                # re-resolves it (confirm hit / ask again on miss) -- the same
                # retry path the zero-candidate email ask already uses.
                _verdict = reasoning.interpret_followup(
                    config, message, intent=schema.intent, collected=collected,
                    asked=list(asked),
                    candidates=[c.get("name") or c.get("email")
                                for c in (pending_attendee_confirm.get("candidates") or [])],
                    history=history_text, now=now,
                )
                _corrected = (
                    (_verdict.get("value") or "").strip()
                    if _verdict.get("kind") == reasoning.CORRECTION else ""
                )
                if _corrected and _looks_like_person_name(_corrected):
                    # Corrected name -> queue it, drop the stale confirm, and fall
                    # through to the write gate which re-searches it.
                    _skip_reply_extract = schema.tool in _RESOLVE_TOOLS
                    _queue_attendee_names(
                        calendar_context,
                        [_corrected, *(pending_attendee_confirm.get("remaining_names") or [])],
                    )
                    calendar_context.pop("pending_attendee_confirm", None)
                else:
                    # Not a recognized confirm/pick/correction reply -- the user's
                    # latest intent always outranks a pending suggestion: check for
                    # a genuinely new, unrelated request before re-asking. "yes"/
                    # "no"/a number/a typed email are all handled above already,
                    # so this only ever runs for text that answers none of them.
                    switch_tool = _detect_tool(config, message, history=history_text, now=now)
                    if switch_tool and switch_tool != schema.tool:
                        calendar_context.pop("pending_attendee_confirm", None)
                        result = _route_detected_tool(
                            user, config, message, switch_tool, conversation_id, calendar_context,
                            carried_schema, carried_collected, list(state.get("asked") or []),
                            history_text, now, referenced, on_chunk,
                        )
                        if isinstance(result, dict):
                            return result
                        schema, collected, asked = result
                    else:
                        # Genuinely unclear, and not a recognized new intent
                        # either -- only now is it correct to re-ask the same
                        # prompt rather than silently dropping it.
                        return {
                            "matched": False, "reply": "attendee_confirm",
                            "message": pending_attendee_confirm["prompt"],
                            "state": _build_state(schema.intent, collected, list(asked), calendar_context),
                            "referenced_attachment": referenced,
                        }
        elif resuming_attendee_email:
            outcome = attendee_resolution.interpret_email_reply(message)
            action = outcome["action"]
            # Keep the pinned event on `collected` so an UPDATE patches it (rather
            # than creating a new event), same as the confirm branch above.
            for _k in ("event_id", "calendar_id", "title"):
                if not collected.get(_k) and pending_attendee_email.get(_k):
                    collected[_k] = pending_attendee_email[_k]
            if action == "typed_email":
                _skip_reply_extract = schema.tool in _RESOLVE_TOOLS
                existing = list(collected.get("attendees") or [])
                if outcome["email"] not in existing:
                    existing.append(outcome["email"])
                collected["attendees"] = existing
                collected["attendees_done"] = True
                _remember_person(calendar_context, pending_attendee_email.get("hint"), outcome["email"])
                _queue_attendee_names(calendar_context, pending_attendee_email.get("remaining_names"))
                calendar_context.pop("pending_attendee_email", None)
                # Fall through: the gate below re-runs and resolves any queued name.
            elif action == "cancel":
                # Give up on this guest -- create/update the event without them,
                # discarding any names still queued.
                calendar_context.pop("pending_attendee_email", None)
                calendar_context.pop("_attendee_name_queue", None)
                collected["attendees_done"] = True
            else:  # retry_name OR unclear -- the reply isn't an email address.
                # The user's latest intent outranks the pending ask: a genuinely
                # new, unrelated request ("what do I have in my calendar") must
                # ESCAPE the email prompt, not be looked up as a contact name.
                # Check for a tool switch BEFORE treating the reply as a name.
                switch_tool = _detect_tool(config, message, history=history_text, now=now)
                if switch_tool and switch_tool != schema.tool:
                    calendar_context.pop("pending_attendee_email", None)
                    calendar_context.pop("_attendee_name_queue", None)
                    result = _route_detected_tool(
                        user, config, message, switch_tool, conversation_id, calendar_context,
                        carried_schema, carried_collected, list(state.get("asked") or []),
                        history_text, now, referenced, on_chunk,
                    )
                    if isinstance(result, dict):
                        return result
                    schema, collected, asked = result
                elif action == "retry_name":
                    # A different name to look up -- hand it to the gate below,
                    # which resolves it (confirm hit / ask again on miss).
                    _skip_reply_extract = schema.tool in _RESOLVE_TOOLS
                    _queue_attendee_names(
                        calendar_context,
                        [outcome["hint"], *(pending_attendee_email.get("remaining_names") or [])],
                    )
                    calendar_context.pop("pending_attendee_email", None)
                else:  # unclear -- re-ask the same prompt.
                    return {
                        "matched": False, "reply": "attendee_email",
                        "message": pending_attendee_email["prompt"],
                        "state": _build_state(schema.intent, collected, list(asked), calendar_context),
                        "referenced_attachment": referenced,
                    }
        elif resuming_delete_scope:
            choice = _interpret_delete_scope(message)
            if choice in ("instance", "following", "series"):
                # Fold the chosen scope + the remembered event id back in, then
                # fall through: resolve_event short-circuits on the event_id and
                # the recurrence re-check below is skipped (`_delete_scope_ack`).
                collected["event_id"] = pending_delete_scope.get("event_id")
                collected["calendar_id"] = pending_delete_scope.get("calendar_id") or collected.get("calendar_id")
                if pending_delete_scope.get("title") and not collected.get("title"):
                    collected["title"] = pending_delete_scope["title"]
                collected["delete_scope"] = choice
                collected["_delete_scope_ack"] = True
                calendar_context.pop("pending_delete_scope", None)
            elif choice == "cancel":
                calendar_context.pop("pending_delete_scope", None)
                return {
                    "matched": False, "reply": "delete_scope_cancelled",
                    "message": "Okay, I've left that recurring event as it is.",
                    "referenced_attachment": referenced,
                }
            else:  # unclear
                # Latest intent outranks the pending prompt: a genuinely new,
                # unrelated request re-routes. Otherwise re-ask — deletion is
                # destructive, so never proceed on an ambiguous reply.
                switch_tool = _detect_tool(config, message, history=history_text, now=now)
                if switch_tool and switch_tool != schema.tool:
                    calendar_context.pop("pending_delete_scope", None)
                    result = _route_detected_tool(
                        user, config, message, switch_tool, conversation_id, calendar_context,
                        carried_schema, carried_collected, list(state.get("asked") or []),
                        history_text, now, referenced, on_chunk,
                    )
                    if isinstance(result, dict):
                        return result
                    schema, collected, asked = result
                else:
                    return {
                        "matched": False, "reply": "delete_scope",
                        "message": _delete_scope_prompt(pending_delete_scope.get("title")),
                        "delete_scope_options": _DELETE_SCOPE_OPTIONS,
                        "state": _build_state(schema.intent, collected, list(asked), calendar_context),
                        "referenced_attachment": referenced,
                    }
        elif not resuming_resolution:
            # The one mid-collection sub-case with no existing signal that the
            # new message might be unrelated (resuming_conflict/resolution are
            # narrow, structured replies to a specific prompt). The user may
            # have abandoned this request and started a different one entirely
            # (e.g. mid-way through "add an event", asking "what do i have on
            # my calendar today" instead of a time) -- checked with the same
            # free, deterministic calendar-intent classifier `_detect_tool`
            # checks first (no LLM), so only a confident classification can
            # override the pending question. Deliberately NOT also falling
            # back to the general keyword router here (unlike `_detect_tool`'s
            # own fresh-message path): it's coarse enough to false-match a
            # genuine answer -- "client meeting" supplying an event's title
            # matched a meeting-related tool during testing -- so only the
            # precise, calendar-specific classifier is trusted to override an
            # in-progress question.
            #
            # This check runs regardless of whether extraction below would
            # also find something: a calendar-list QUESTION like "...today"
            # still contains an extractable date ("today"), so gating this on
            # "extraction found nothing" would silently treat it as answering
            # the pending question instead of recognizing the topic switch --
            # exactly the reported bug.
            #
            # Generic confirm/continue replies ("yes", "okay", "add it", "do it")
            # MUST stay on the pending action — never reclassify / switch domains.
            switch_tool = None
            if not _looks_like_confirm_answer(message):
                switch_tool = _demote_meet(
                    calendar_flow.classify_calendar_intent(message), message,
                )
            # A clearly different-DOMAIN request asked mid-collection (e.g. a
            # Gmail question while filling in a dinner event) is a real topic
            # switch. Stash the unfinished action first so "continue the dinner"
            # can resume it, then answer the new request — instead of ignoring
            # it (the old behaviour: the calendar-only classifier returned None
            # for a Gmail question, so the email ask was silently dropped and the
            # pending question re-asked). Uses the full detector, but gated on a
            # different connector so a genuine field answer ("client meeting",
            # "7pm") never trips it. Confirm-shaped replies are excluded above.
            if not switch_tool and not _looks_like_confirm_answer(message):
                detected = _detect_tool(config, message, history=history_text, now=now)
                if detected and _different_domain(detected, schema.tool):
                    _remember_pending_action(conversation_id, schema.intent, collected, asked)
                    result = _route_detected_tool(
                        user, config, message, detected, conversation_id, calendar_context,
                        None, {}, [], history_text, now, referenced, on_chunk,
                    )
                    if isinstance(result, dict):
                        return result
                    schema, collected, asked = result
                elif _turn_decision == reasoning.OUT_OF_SCOPE or reasoning.looks_like_unrelated_chat(message):
                    # Decision layer (or heuristic) says this isn't a slot answer.
                    return _offtopic_while_pending(
                        message, conversation_id, schema, collected, asked,
                        calendar_context, referenced,
                    )
            elif switch_tool and _is_create_family_continuation(schema, switch_tool):
                # create_reminder shares calendar_create_event; meet ↔ event.
                # Comparing switch_tool != schema.tool wiped title/time/date.
                log.info(
                    "[Orchestrator] create-family continuation tool=%s switch=%s slots=%s",
                    schema.tool, switch_tool, sorted((collected or {}).keys()),
                )
                schema, collected = _apply_create_family_continuation(
                    schema, dict(collected or {}), switch_tool, message,
                )
            elif switch_tool and switch_tool != schema.tool:
                # Same-domain topic switch (e.g. glancing at the calendar —
                # "what do I have tomorrow?" — mid create). Stash the unfinished
                # action first so "continue the dinner" can resume it, then route
                # the new request. Safe to stash here (unlike the broad-detector
                # path above) because classify_calendar_intent is the precise,
                # trusted signal, so this is never a misread field answer.
                _remember_pending_action(conversation_id, schema.intent, collected, asked)
                # Confirmed switch -- route this turn fresh, mirroring the
                # `else:` branch below (route by connection, resolve schema,
                # seed collected) instead of continuing the stale schema.
                switch_tool = _fallback_tool_for_unconnected_tasks(user, switch_tool, message)
                switch_tool, switch_ask_provider, switch_provider = _route_by_connection(
                    user, switch_tool, message, preferred=_recall_provider(conversation_id))
                _remember_provider(conversation_id, switch_provider)
                if switch_provider == "both":
                    switch_spec = tool_registry.get_spec(switch_tool)
                    if switch_spec and switch_spec.mode == "read":
                        calendar_context["both_providers_tool"] = switch_tool
                    else:
                        switch_ask_provider = True
                if switch_ask_provider:
                    calendar_context["pending_provider"] = {"tool": switch_tool, "message": message}
                    clarify_message = (
                        "I can't send or create on both accounts at once — which one should I "
                        "use, Google or Microsoft?"
                        if switch_provider == "both" else
                        "You have both Google and Microsoft connected. Which should I use "
                        "for this — Google or Microsoft?"
                    )
                    return {"matched": False, "reply": "clarify_provider",
                            "message": clarify_message,
                            "state": calendar_flow.state_with_calendar_context(None, {}, [], calendar_context),
                            "referenced_attachment": referenced}
                new_schema = intent_schemas.resolve(switch_tool) if switch_tool else None
                if new_schema is not None:
                    schema, collected, asked = new_schema, {}, []
                    if schema.extractor not in ("calendar", "none"):
                        collected = _seed_from_router(message, switch_tool, schema)
                    if schema.tool in _RESOLVE_TOOLS:
                        collected = calendar_flow.seed_from_calendar_context(
                            collected, calendar_context, schema.tool,
                        )
                # else: classified tool didn't resolve to a real schema (shouldn't
                # happen) -- schema/collected/asked stay as the carried ones,
                # extracted normally at the shared tail below.
    else:
        # A bare follow-up that modifies the event we're already talking about
        # ("add Jagan", "invite Shruthi", "remove Nidhi") is an UPDATE of that
        # event, never a new create — the stateless classifier can't see the
        # remembered event, so decide it here where calendar_context is known.
        # Confirm/continue replies ("add it", "yes", "do it") are never attendee
        # adds — they belong to whatever pending confirm/action is in flight.
        follow_up = (
            None if _looks_like_confirm_answer(message)
            else _follow_up_calendar_intent(message, calendar_context)
        )
        if follow_up is not None:
            schema = intent_schemas.for_tool(follow_up["tool"])
            ref = event_resolution.single_referenced_event(calendar_context) or {}
            collected = {
                "event_id": ref.get("id"),
                "calendar_id": ref.get("calendar_id") or "primary",
            }
            if ref.get("summary"):
                collected["title"] = ref["summary"]  # lookup key only, not a rename
            asked = []
            _skip_reply_extract = True   # attendee already parsed; don't re-extract
            _follow_up_update = True
            if follow_up["op"] == "add":
                if follow_up.get("email"):
                    collected["attendees"] = [follow_up["email"]]
                    collected["attendees_done"] = True
                elif follow_up.get("name"):
                    # Hand to the write gate, which resolves the name -> email
                    # (contacts/mail/knowledge) and confirms/asks as needed.
                    _queue_attendee_names(calendar_context, [follow_up["name"]])
            else:  # remove an attendee from the existing event
                roster = _roster_emails(ref) or _live_event_roster(user, ref)
                target = follow_up.get("email") or follow_up.get("name")
                matched, _unresolved = _resolve_removal_targets([target], roster)
                if not matched:
                    who = follow_up.get("name") or follow_up.get("email")
                    return {
                        "matched": False, "reply": "attendee_not_on_event",
                        "message": (f'I couldn\'t find "{who}" on that event, so there\'s '
                                    "nothing to remove."),
                        "state": _build_state(schema.intent, collected, [], calendar_context),
                        "referenced_attachment": referenced,
                    }
                collected["attendees"] = matched
                collected["attendees_mode"] = "remove"
                collected["attendees_done"] = True
        else:
            # Additive: ordinal pick from last_search_results ("the second one")
            # before fresh tool routing — extends event memory, does not replace it.
            ordinal_event = (
                None if _looks_like_confirm_answer(message)
                else event_resolution.select_ordinal_from_search(message, calendar_context)
            )
            if ordinal_event is not None and event_resolution.is_bare_ordinal_pick(message):
                title = (
                    ordinal_event.get("summary")
                    or ordinal_event.get("title")
                    or "that event"
                )
                msg = f'Okay — I\'ll use "{title}". What would you like to do with it?'
                _stream_words(msg, on_chunk)
                return {
                    "matched": False,
                    "reply": "event_selected",
                    "message": msg,
                    "state": calendar_flow.state_with_calendar_context(
                        None, {}, [], calendar_context,
                    ),
                    "referenced_attachment": referenced,
                }
            tool = _detect_tool(config, message, history=history_text, now=now, trace=trace,
                                calendar_context=calendar_context)
            result = _route_detected_tool(
                user, config, message, tool, conversation_id, calendar_context,
                carried_schema, carried_collected, list(state.get("asked") or []),
                history_text, now, referenced, on_chunk,
            )
            if isinstance(result, dict):
                return result
            schema, collected, asked = result

    spec = tool_registry.get_spec(schema.tool)
    connector_key = spec.connector_key if spec else None

    if connector_key and not pp.service_available(config, connector_key):
        return {"matched": False, "reply": "unavailable",
                "message": smalltalk.unavailable_reply(connector_key),
                "referenced_attachment": referenced}

    # The question the user is ANSWERING this turn is the one that was pending
    # BEFORE we consume their reply -- capture it now, because extraction below
    # fills the field (e.g. "5 pm" -> endTime) and would otherwise make attendees
    # look like the current question, misreading the time answer as an invitee.
    _qs_before_extract = schema.questions_for(collected)
    _attendees_is_current = bool(_qs_before_extract) and _qs_before_extract[0].get("field") in (
        "attendees", "attendees_more",
    )
    # Reason about the reply BEFORE extracting it, so a correction ("I said
    # Jagan", "actually Taj", "no, 3 PM") is understood as a replacement value
    # rather than searched/stored literally. This is the shared, all-slots
    # generalisation of the attendee-only lead-in stripping: whatever slot is
    # being collected, the corrected content — not the framing — is what gets
    # extracted. LLM-first via reasoning.interpret_followup, deterministic
    # fallback otherwise. Only a CORRECTION rewrites the text; a plain answer,
    # a confirmation, a cancellation (handled centrally above) or a genuine new
    # intent (handled by the switch branches above) all leave it untouched.
    reply_for_extract = message
    if not _skip_reply_extract and mid_collection:
        _pending_fields = [q.get("field") for q in _qs_before_extract if q.get("field")]
        # Reuse the decision-layer verdict when present (already ran interpret_followup).
        _verdict = _turn_verdict if isinstance(_turn_verdict, dict) else None
        if _verdict is None:
            _verdict = reasoning.interpret_followup(
                config, message, intent=schema.intent, collected=collected,
                asked=asked or _pending_fields, history=history_text, now=now,
            )
        if _verdict.get("kind") == reasoning.CORRECTION and _verdict.get("value"):
            reply_for_extract = _verdict["value"]
        elif (
            (_turn_decision in (reasoning.NEW_REQUEST, reasoning.GENERAL_QUERY, reasoning.OUT_OF_SCOPE)
             or _verdict.get("kind") == reasoning.NEW_INTENT)
            and not _looks_like_confirm_answer(message)
        ):
            # Supported tools interrupt; offtopic never loops on the pending slot.
            detected = _detect_tool(config, message, history=history_text, now=now)
            if detected and _is_create_family_continuation(schema, detected):
                schema, collected = _apply_create_family_continuation(
                    schema, dict(collected or {}), detected, message,
                )
            elif detected and detected != schema.tool:
                _remember_pending_action(conversation_id, schema.intent, collected, asked)
                result = _route_detected_tool(
                    user, config, message, detected, conversation_id, calendar_context,
                    None, {}, [], history_text, now, referenced, on_chunk,
                )
                if isinstance(result, dict):
                    return result
                schema, collected, asked = result
            elif (
                _turn_decision == reasoning.OUT_OF_SCOPE
                or reasoning.looks_like_unrelated_chat(message)
            ):
                return _offtopic_while_pending(
                    message, conversation_id, schema, collected, asked,
                    calendar_context, referenced,
                )
            # NEW_REQUEST with no tool match: fall through to extract / re-ask.
    if not _skip_reply_extract:
        updates = _extract(config, schema, collected, asked, reply_for_extract, now,
                           history=history_text, calendar_context=calendar_context)
        stage = meeting_workflow.sync_stage(calendar_context, schema, collected)
        if mid_collection and meeting_workflow.is_meeting_create_tool(schema.tool):
            updates = meeting_workflow.protect_updates(
                collected, updates, message=reply_for_extract, stage=stage,
            )
        collected = _merge(collected, updates)

    # Schedule reads (list events/tasks, free-busy): message date wins; else
    # reuse lastWindow from a prior turn ("tomorrow's tasks" → "any meetings?").
    if getattr(schema, "tool", None) in calendar_flow._SCHEDULE_WINDOW_TOOLS:
        collected = calendar_flow.apply_schedule_window(
            reply_for_extract if not _skip_reply_extract else message,
            collected, calendar_context, now,
        )

    # WAIT_INVITE: "no" / "don't invite" / "skip attendees" is a boolean skip —
    # never treat it as a contact-search query.
    if (
        meeting_workflow.is_meeting_create_tool(getattr(schema, "tool", None))
        and not resuming_attendee_confirm
        and not resuming_attendee_email
        and meeting_workflow.is_skip_invite(message)
        and (
            meeting_workflow.derive_stage(schema, collected, calendar_context)
            == meeting_workflow.STAGE_WAIT_INVITE
            or any(
                q.get("field") in ("attendees", "attendees_more")
                for q in (schema.questions_for(collected) if schema else [])
            )
            or "attendees" in (asked or [])
            or "attendees_done" in (asked or [])
        )
    ):
        collected["attendees_skipped"] = True
        collected["attendees_done"] = True
        # Keep only real emails already confirmed; drop noise like "no".
        collected["attendees"] = [
            a for a in (collected.get("attendees") or []) if slot_filler.is_email(a)
        ]
        calendar_context.pop("pending_attendee_confirm", None)
        calendar_context.pop("pending_attendee_email", None)
        calendar_context.pop("_attendee_name_queue", None)
        meeting_workflow.sync_stage(calendar_context, schema, collected)

    # A bare attendee NAME ("invite Taj", "book a meeting with Taj") needs
    # resolving to a real email before it can go anywhere near the connector --
    # short-circuit here, before the normal missing-field question below ever
    # gets a chance to just ask for an email address outright. Skipped when
    # this very turn is already the answer to a pending confirm/pick prompt
    # (handled above) -- extracting a fresh hint from that same reply text
    # would be wrong. Re-fires correctly for each additional invitee during
    # the "anyone else?" round below, since extract_attendee_name_hint itself
    # returns None once the message already carries a literal email instead.
    if (schema.tool in _ATTENDEE_HINT_TOOLS and not resuming_attendee_confirm
            and not resuming_attendee_email and not _follow_up_update
            and not collected.get("attendees_skipped")):
        # extract_attendee_name_hint treats the WHOLE reply as an attendee name
        # when "attendees" is in `asked` -- but `asked` accumulates every field
        # ever presented, so on a title/time turn it would misread "project sync"
        # or "5 pm" as an invitee. Only allow that whole-reply fallback when
        # attendees was the question actually being answered this turn (computed
        # pre-extraction above); explicit cues ("invite Bob") still resolve
        # regardless, since asked=None still lets the cue regex match.
        # Use the reasoned reply text so a corrected invitee ("actually Taj",
        # "I said Jagan") resolves the NAME, not the framing — the same
        # correction handling now applied to every other slot above.
        hint = slot_filler.extract_attendee_name_hint(
            reply_for_extract, asked if _attendees_is_current else None,
        )
        # A deferred add ("add Rizwan to a meeting" that first needed the event
        # picked from a selection card): once the event is resolved (event_id set),
        # pick the stashed name back up so the attendee resolves now.
        pending_hint = calendar_context.pop("_pending_attendee_hint", None)
        if not hint and pending_hint and collected.get("event_id"):
            hint = pending_hint
        # For an update ("add <name> to that meeting") the attendee only makes sense
        # once we know WHICH event. Resolve it BEFORE the name->email confirm so
        # (a) the pick reply next turn patches the right event, and (b) the real
        # event summary overwrites any bogus title the extractor pulled out of
        # "add Rizwan…" (which would otherwise rename the event on patch).
        if (
            hint and schema.tool in _RESOLVE_TOOLS and not collected.get("event_id")
            and (pp.has_service(user, connector_key) if connector_key else True)
        ):
            ev = _resolve_event_payload(
                user, schema.tool, collected, {}, now, calendar_context, message=message,
            )
            if ev["status"] == event_resolution.RESOLVED:
                resolved_ev = ev["event"]
                collected["event_id"] = resolved_ev["event_id"]
                collected["calendar_id"] = resolved_ev.get("calendar_id")
                if resolved_ev.get("title"):
                    collected["title"] = resolved_ev["title"]
            else:
                # Can't pin a single event yet — identify it first (selection card
                # or not-found, handled by the resolve block below), stashing the
                # name so the add resumes after the user picks the event.
                calendar_context["_pending_attendee_hint"] = hint
                hint = None
        # "invite him too" / "add her" — resolve the pronoun to the person we
        # already resolved this conversation, instead of a fresh contact search.
        recalled = None if hint else _recalled_person_email(calendar_context, message)
        if recalled:
            existing = list(collected.get("attendees") or [])
            if recalled not in existing:
                existing.append(recalled)
            collected["attendees"] = existing
            collected["attendees_done"] = True
        elif hint:
            # Resolve the invitee through the shared write gate below: a single
            # high-confidence exact match is added automatically; several matches
            # confirm; no match asks for the address. Queuing (rather than
            # resolving+confirming inline here) keeps create and follow-up-update
            # attendee handling identical and in one place.
            _queue_attendee_names(calendar_context, [hint])

    # Gate every calendar WRITE: no attendee without a valid email address may
    # reach the connector. Runs after extraction/hint handling so it also catches
    # a bare name the LLM extractor dropped straight into `collected['attendees']`
    # (the "add harish" -> Google 400 bug). Path-independent: whatever put a
    # non-email there, this resolves it to an address or asks the user.
    if schema.tool in _ATTENDEE_HINT_TOOLS and not collected.get("attendees_skipped"):
        gate = _gate_write_attendees(user, schema, collected, calendar_context, asked, referenced)
        if gate is not None:
            meeting_workflow.sync_stage(calendar_context, schema, collected)
            if isinstance(gate.get("state"), dict):
                gate["state"] = _build_state(
                    schema.intent, collected, list(asked), calendar_context,
                )
            return gate

    # The optional "anyone else?" round closes on an explicit decline ("no",
    # "that's everyone"): mark it done so the schema is complete and the meeting
    # books now, merging every value collected so far. Any other reply re-asks —
    # completing on an unclear reply would book the meeting and email everyone
    # invited, far worse than one more question. Robust to a client that dropped
    # the carried `asked`: we ALSO detect the round from the schema's own current
    # question, so a decline can never strand a fully-specified meeting on a
    # follow-up question it already answered.
    if (
        not collected.get("attendees_done")
        and slot_filler.is_decline(message)
        and (
            "attendees_done" in asked
            or any(q.get("field") == "attendees_more" for q in schema.questions_for(collected))
        )
    ):
        collected["attendees_done"] = True

    # Gmail search: translate the plain-English request ("mails I got today",
    # "unread from Amazon") into real Gmail operators. Without this the whole
    # sentence is used as a literal full-text query and matches nothing.
    if schema.tool == "gmail_search_messages":
        collected["query"] = gmail_query.build_gmail_query(message, now, user=user)

    # Destination-aware travel: when the user named a place, confirm/disambiguate
    # via Places before asking for GPS (origin is only needed when we plan).
    # A fresh destination phrase replaces any unfinished place/event prompt.
    if (
        schema.tool == "travel_plan_trip"
        and (collected.get("destination") or "").strip()
    ):
        calendar_context.pop(destination_travel.PENDING_KEY, None)
        return _start_destination_travel(
            user, collected["destination"].strip(), calendar_context, referenced,
            now=now, tzinfo=now.tzinfo,
        )

    _apply_weather_location_context(schema, collected, message, calendar_context)
    schema = _apply_weather_time_scope(schema, collected, message, calendar_context)

    # Loop brake: same weather city ask ≥2 times + affirm/demand → force best place.
    if (
        schema.tool in _WEATHER_TOOLS
        and not collected.get("location")
        and int(calendar_context.get("weather_location_ask_count") or 0) >= 2
        and (
            location_mod.is_location_affirmation(message)
            or location_mod.message_wants_current_location(message)
            or location_mod.is_bare_weather_demand(message)
        )
    ):
        if user_location:
            collected["location"] = location_mod.coords_str(user_location)
        elif calendar_context.get("active_weather_location"):
            collected["location"] = calendar_context["active_weather_location"]
        else:
            collected["location"] = "my location"

    if _resolve_here(schema, collected, message, user_location,
                     config=config, client_ip=client_ip) == "needs_location":
        calendar_context["pending_location_repair"] = {
            "tool": schema.tool,
            "intent": schema.intent,
            "message": message,
        }
        _remember_calendar_context(conversation_id, calendar_context)
        return {"matched": False, "reply": "needs_location",
                "message": "To answer that from your current location, I need to use your "
                           "location. Please allow location access and try again.",
                "state": _build_state(None, {}, [], calendar_context),
                "referenced_attachment": referenced}

    svc = scope_registry.get_service(connector_key) if connector_key else None
    base = {
        "matched": True,
        "intent": schema.intent,
        "action": schema.intent,
        "tool": schema.tool,
        "function": schema.tool,
        "mode": schema.mode,
        "collected": collected,
        "connector": connector_key,
        "service_label": svc.label if svc else None,
        "connected": pp.has_service(user, connector_key) if connector_key else True,
        "suggestions": conversation_context.follow_up_suggestions(
            config, schema, history_text, message,
            user=user, preferred_provider=_recall_provider(conversation_id),
        ),
        "referenced_attachment": referenced,
    }

    # "When am I free tomorrow?" — a find-free-time read that names a date but
    # no explicit time window gets the day's REAL open gaps computed across the
    # whole working day (via free_time), answered as prose, instead of the
    # schema's 1-hour freebusy default (startTime defaults to 09:00 in compile).
    # A message that DID name a window ("free between 2 and 6") carries a
    # startTime, so it falls through to the normal windowed freebusy path.
    if (
        schema.tool == "calendar_find_free_time"
        and collected.get("startDate")
        and not collected.get("startTime")
        and base["connected"]
    ):
        gaps = free_time.compute_free_windows(
            user, _provider_for_tool(schema.tool), collected["startDate"], now.tzinfo,
        )
        if gaps is not None:
            return {
                "matched": False,
                "reply": "free_time",
                "message": free_time.phrase_availability(gaps),
                "referenced_attachment": referenced,
            }

    # Infer a default title from confirmed attendees (#4) instead of asking for a
    # subject when the user already named who -- create only (an update keeps the
    # existing event's title), and only when no title was given.
    if (
        schema.tool in _CREATE_ATTENDEE_TOOLS
        and not (collected.get("title") or "").strip()
        and collected.get("attendees")
    ):
        _inferred = _infer_event_title(collected, _attendee_name_map(calendar_context))
        if _inferred:
            collected["title"] = _inferred

    # Bulk "mark everything/all as done" — satisfy the complete_task requirement
    # without treating "everything" as a task title (which would re-list on miss).
    if (
        schema.tool in ("tasks_complete_task", "microsoft_todo_complete_task")
        and not collected.get("complete_all")
        and not collected.get("task_id")
        and (
            intent_router.is_bulk_task_complete(message)
            or intent_router.is_bulk_task_title((collected.get("title") or "").strip())
        )
    ):
        collected["complete_all"] = True
        collected.pop("title", None)

    if not schema.is_complete(collected):
        questions = schema.questions_for(collected)
        next_asked = [f for q in questions for f in q.get("fields", [q["field"]])]
        missing_fields = [q["field"] for q in questions]
        # Count weather city asks so a repeated "which place?" + affirm can force-complete.
        if (
            schema.tool in _WEATHER_TOOLS
            and "location" in missing_fields
            and not calendar_context.get("weather_clarification_resolved")
        ):
            calendar_context["weather_location_ask_count"] = (
                int(calendar_context.get("weather_location_ask_count") or 0) + 1
            )
        ask = None
        # A create/meet request missing ONLY the time (a date is already
        # known) gets real free-time gaps computed from the calendar instead
        # of a generic "what time should it start?" -- never a random
        # suggested hour (US: "Free Time Assistant"). Falls back to the
        # normal question when not connected, the read fails, or the day is
        # entirely free/packed (nothing useful to say beyond the plain ask).
        if (
            schema.tool in _TIME_VALIDATED_TOOLS
            and "startTime" in missing_fields
            and collected.get("startDate")
            and base["connected"]
        ):
            gaps = free_time.compute_free_windows(
                user, _provider_for_tool(schema.tool), collected["startDate"], now.tzinfo,
            )
            if gaps is not None:
                ask = free_time.phrase_free_windows(gaps)
        if ask is None:
            ask = llm_extractor.phrase_question(
                config, schema.intent, questions, collected, message, history=history_text, now=now,
            )
        base.update({
            "complete": False,
            "missing_fields": missing_fields,
            "questions": questions,
            "ask": ask,
            "state": _build_state(schema.intent, collected, next_asked, calendar_context),
        })
        return base

    validation_errors = schema.validation_errors(collected)
    # Calendar write tools also get time-sanity checks (past date/time, inverted
    # or zero-length end) before we ever build a payload or hit the connector.
    if schema.tool in _TIME_VALIDATED_TOOLS:
        allow_past = bool(config.get("ALLOW_PAST_EVENTS", False))
        validation_errors = validation_errors + intent_schemas.calendar_time_errors(
            collected, now, allow_past=allow_past,
        )
    if validation_errors:
        error_text = " ".join(validation_errors)
        base.update({
            "complete": False,
            "missing_fields": [],
            "questions": [],
            # The "collecting" bubble reads `ask` (falling back to `questions`,
            # which is empty here) -- `message` alone would render as a blank
            # bubble, so set both.
            "ask": error_text,
            "message": error_text,
            "state": _build_state(schema.intent, collected, list(asked), calendar_context),
        })
        return base

    # Compile with the timezone THIS request's `now` was actually resolved in
    # (the client's real zone, when it sent one — see `_now`/`_valid_tz_name`),
    # not always the server's DEFAULT_TIMEZONE, so the event lands on the
    # user's real calendar day/hour rather than the server's.
    now_tzinfo = getattr(now, "tzinfo", None)
    now_tz_name = now_tzinfo.key if ZoneInfo is not None and isinstance(now_tzinfo, ZoneInfo) else None
    payload = schema.compile(collected, now, now_tz_name or config.get("DEFAULT_TIMEZONE"))

    # An unscoped "what are my mails"/"show me my inbox" listing gets the clean
    # {from, subject}-only shape, not the richer per-message payload a narrower
    # search (sender, unread, invoices, ...) still needs. `/execute` is a
    # separate HTTP call that never sees this original message text, so a
    # marker riding along on the compiled payload (popped off before dispatch,
    # see api/automation.py's execute()) is the only channel available --
    # same leading-underscore-internal-key convention as `_conflict_ack`.
    if schema.tool in ("gmail_search_messages", "outlook_mail_search_messages") and gmail_query.is_broad_mail_listing(message):
        payload["_mail_list_trim"] = True

    # TALO's job is to understand the existing schedule before creating
    # something new, not to create blindly -- look at what's already on the
    # calendar around this time and ask before committing to an overlap, a
    # back-to-back gap, a likely duplicate, or an unusual hour. Skipped once
    # the user has already answered this exact prompt (`_conflict_ack`, set
    # by the `resuming_conflict` branch above) and when not connected (the
    # check needs a live calendar read; an unconnected user already gets the
    # separate "connect this" prompt once execution is attempted).
    if (
        schema.tool in _CONFLICT_CHECKED_TOOLS
        and not collected.get("_conflict_ack")
        and base["connected"]
    ):
        try:
            conflict = conflict_check.check(user, _provider_for_tool(schema.tool), payload, now.tzinfo)
        except Exception:  # noqa: BLE001 - a broken conflict check must never block scheduling
            log.exception("collect: conflict check failed")
            conflict = None
        if conflict:
            calendar_context["pending_conflict"] = {**conflict, "intent": schema.intent}
            base.update({
                "complete": False,
                "missing_fields": [],
                "questions": [],
                "reply": "schedule_conflict",
                "conflict": conflict,
                "ask": conflict["message"],
                "message": conflict["message"],
                "state": _build_state(schema.intent, collected, list(asked), calendar_context),
            })
            return base

    if schema.tool in _RESOLVE_TOOLS:
        outcome = _resolve_event_payload(
            user, schema.tool, collected, payload, now, calendar_context, message=message,
        )
        if outcome["status"] == event_resolution.SELECTION:
            # Several candidates: return the structured selection so the frontend
            # renders selectable cards. The user taps one; the client re-calls
            # with `state.collected.event_id` set and resolution resumes.
            selection = outcome["selection"]
            base.update({
                "complete": False,
                "missing_fields": ["event_id"],
                "questions": [],
                "reply": "event_selection",
                "event_selection": selection,
                "ask": selection["message"],
                "message": selection["message"],
                "state": _build_state(schema.intent, collected, ["event_id"], calendar_context),
            })
            return base
        if outcome["status"] == event_resolution.NONE:
            questions = schema.questions_for(collected)
            base.update({
                "complete": False,
                "missing_fields": [q["field"] for q in questions] or ["title"],
                "questions": questions,
                "ask": outcome["message"],
                "message": outcome["message"],
                "state": _build_state(
                    schema.intent, collected,
                    [f for q in questions for f in q.get("fields", [q["field"]])],
                    calendar_context,
                ),
            })
            return base
        # Resolved to exactly one event — fold its ids into the execute payload
        # and the carried collected (mirrors the pre-engine behavior).
        resolved = outcome["event"]
        payload = {**payload, **resolved}
        collected = {**collected, **resolved}

        # Recurring-delete scope: if the resolved cancel target is part of a
        # series, pause and ask whether to remove just this occurrence, this and
        # all following, or the whole series — unless the user already chose
        # (`_delete_scope_ack`, set by the resume branch above). One live GET on
        # the resolved id (path-independent — works for a tapped selection card,
        # which carries only the id). Google only. Never blocks: a failed lookup
        # reports "not recurring", so a plain delete proceeds.
        if (
            schema.tool == "calendar_cancel_event"
            and not collected.get("delete_scope")
            and not collected.get("_delete_scope_ack")
            and base["connected"]
        ):
            rec = calendar_flow.recurrence_info(
                user, "google", resolved.get("event_id"), resolved.get("calendar_id"),
            )
            if rec.get("is_recurring"):
                calendar_context["pending_delete_scope"] = {
                    "intent": schema.intent,
                    "event_id": resolved.get("event_id"),
                    "calendar_id": resolved.get("calendar_id"),
                    "title": resolved.get("title"),
                }
                prompt = _delete_scope_prompt(resolved.get("title"))
                base.update({
                    "complete": False,
                    "missing_fields": [],
                    "questions": [],
                    "reply": "delete_scope",
                    "ask": prompt,
                    "message": prompt,
                    "delete_scope_options": _DELETE_SCOPE_OPTIONS,
                    "state": _build_state(schema.intent, collected, list(asked), calendar_context),
                })
                return base

    # Resolve a task's title -> id, but only when connected (the list call needs a
    # live connection; an unconnected user just gets the connect prompt instead).
    if schema.tool in _TASK_RESOLVE_TOOLS and base["connected"]:
        resolved, resolve_error = _resolve_task_payload(
            user, schema.tool, collected, payload,
            message=message, calendar_context=calendar_context, history=history_text,
        )
        if resolve_error:
            questions = schema.questions_for(collected)
            base.update({
                "complete": False,
                "missing_fields": [q["field"] for q in questions] or ["title"],
                "questions": questions,
                "message": resolve_error,
                "state": _build_state(
                    schema.intent, collected,
                    [f for q in questions for f in q.get("fields", [q["field"]])],
                    calendar_context,
                ),
            })
            return base
        if resolved:
            payload = resolved
            if resolved.get("complete_all"):
                collected["complete_all"] = True
                collected["task_ids"] = list(resolved.get("task_ids") or [])
                # Satisfy the title requirement without inventing a fake name.
                collected.pop("title", None)

    # "How many unread emails?" / "count my emails" wants a NUMBER, answered
    # now (instead of deferring to /execute, which has no natural-language
    # rendering for a bare {query, count} shape -- there's no "list" for the
    # client to render). A failure here (not connected, upstream error) falls
    # through to the normal read path below, which surfaces the standard
    # connect-prompt/error handling instead of a special case here.
    if schema.tool in ("gmail_count_messages", "outlook_mail_count_messages"):
        try:
            result = tool_registry.run_read(user, schema.tool, payload)
        except Exception:  # noqa: BLE001 — best-effort; fall through to the normal path
            result = None
        if result is not None:
            return {"matched": False, "reply": "email_count_result",
                    "message": email_flow.count_reply_text(result.get("query"), result.get("count", 0)),
                    "referenced_attachment": referenced}

    # A fresh "check emails from Taj" / "what does the Gemini email say" style
    # question wants CONTENT, not just a list of subjects: search now (instead
    # of deferring to the client's normal /execute call) and synthesise a
    # direct answer from the best match's body + attachments. Only Gmail
    # (single-provider) is deep-read-aware for now -- the "both providers"
    # merge path just below keeps its existing plain-list behaviour.
    if schema.tool == "gmail_search_messages" and email_flow.wants_deep_read(message):
        search_result = email_flow.search(user, payload.get("query", ""), max_results=5)
        if search_result and search_result.get("messages"):
            results = email_flow.email_context_results(search_result["messages"])
            _remember_email_context(conversation_id, results)
            answer = email_flow.answer_with_content(config, user, message, results[0]["message_id"])
            if answer:
                return {"matched": False, "reply": "email_reply", "message": answer,
                        "referenced_attachment": referenced}
        elif search_result is not None:
            # A genuine zero-result search -- explain what was searched
            # instead of a bare "nothing found" (the spec's requested phrasing).
            hint = gmail_query.extract_sender_hint(message)
            if hint:
                from app.services.sender_resolution_service import resolve_person_candidates
                candidates = resolve_person_candidates(user, hint)
                names = [c["name"] for c in candidates if c.get("name")] or None
                no_match_text = email_flow.no_match_message(hint, names)
            else:
                no_match_text = "No emails matched your search."
            return {"matched": False, "reply": "email_reply", "message": no_match_text,
                    "referenced_attachment": referenced}

    # "Both" was requested for a read twin (calendar/mail/etc): run it against
    # both connectors with the SAME compiled payload and merge, instead of the
    # normal single-tool handoff to /execute (which only ever calls one).
    both_tool = calendar_context.pop("both_providers_tool", None)
    if both_tool == schema.tool:
        entry = _TWIN_BY_TOOL.get(schema.tool)
        if entry:
            return {
                "matched": False, "reply": "both_providers_result",
                "message": _run_both_providers(user, entry, payload),
                "referenced_attachment": referenced,
            }

    collected.pop("_conflict_ack", None)
    collected.pop("_delete_scope_ack", None)
    # This action is now fully collected — drop any stashed copy of the same
    # action so a later "continue …" doesn't resurrect a finished one.
    _clear_pending_action(conversation_id, only_intent=schema.intent)

    # Remember the weather place for follow-ups ("How about tomorrow?").
    if schema.tool in _WEATHER_TOOLS:
        loc = collected.get("location")
        if loc and not location_mod.is_here_token(loc):
            # Prefer a human place label over raw coords when we have one; coords
            # still work for follow-up geocode.
            calendar_context["active_weather_location"] = loc
            calendar_context["weather_clarification_resolved"] = True
            calendar_context["weather_location_ask_count"] = 0
        calendar_context.pop("pending_location_repair", None)

    # HITL: once every required field is present and the write's provider is
    # connected, return a confirmable preview — never auto-pass confirmed=True.
    # Only /approve (or an explicit confirm turn) may execute the write.
    # ponytail: contact/task mutation helpers still call execution_policy with
    # confirmed=True after selection; lift those to the same preview gate when
    # product wants chip+bubble parity for contacts/tasks (security-analysis P0).
    if schema.mode == "write" and base["connected"]:
        preview_msg = action_summary.confirm_preview(schema.intent, payload)
        base.update({
            "complete": True,
            "missing_fields": [],
            "questions": [],
            "payload": payload,
            "requires_confirmation": True,
            "reply": "confirm",
            "message": preview_msg,
            "ask": preview_msg,
            "state": _build_state(schema.intent, collected, [], calendar_context),
        })
        return base

    base.update({
        "complete": True,
        "missing_fields": [],
        "questions": [],
        "payload": payload,
        "state": _build_state(schema.intent, collected, [], calendar_context),
    })
    return base


# --- streaming chat endpoint (POST /api/automation/chat/stream) ----------

def _persist_assistant_turn(user, convo: Conversation, result: dict) -> str | None:
    """Best-effort persistence of the assistant's turn; returns the new message id.

    A tool-routing result (``matched: True``) is stored as ``kind="collecting"``
    — it is a proposal/slot-filling state the client still has to run through
    ``/execute`` or ``/approve``, not an executed result — mirroring exactly what
    the frontend already renders for that reply shape. Everything else
    (``matched: False``: vision answers, smalltalk, clarifications) is stored as
    plain ``kind="text"``. A ``context_reply`` (memory/retrieval-informed answer)
    additionally has its ``retrieved_context``/``memory_used`` debug info stored
    in ``result``, read back verbatim by the retrieval-transparency endpoint —
    a recomputation later could disagree with what was actually used.

    A ``matched: True, complete: True`` result has neither ``message`` nor
    ``ask`` — there's nothing to say yet, the client is about to call
    ``/execute``/``/approve`` and persist THAT turn's real text separately —
    so it's skipped here rather than saving an empty placeholder bubble.
    """
    try:
        matched = bool(result.get("matched"))
        text = result.get("message") or result.get("ask") or ""
        if matched and not text:
            return None
        kind = "collecting" if matched else "text"
        contents = [MessageContent(type=CONTENT_TEXT, text=text)] if text else []
        # Keep the retrieval-transparency debug AND the follow-up suggestions on
        # the stored prose reply, so both the reference chips and the suggestion
        # chips come back on reload rather than only appearing live.
        extras = {k: result[k] for k in ("retrieved_context", "memory_used", "knowledge_used", "suggestions") if k in result}
        stored_result = result if matched else (extras or None)
        message, _linked = chat_message_service.append_message(
            user, convo, ROLE_ASSISTANT, text=text, kind=kind,
            tool=(result.get("tool") if matched else None),
            result=stored_result,
            contents=contents,
        )
        return str(message.id)
    except Exception:  # noqa: BLE001
        log.exception("stream_reply: failed to persist the assistant's message")
        return None


def stream_reply(user, config, message: str, state: dict | None,
                  conversation_id: str | None = None, user_location: dict | None = None,
                  attachment_ids: list | None = None, timezone: str | None = None,
                  client_ip: str | None = None):
    """Generator of ``(event_name, payload)`` tuples for the streaming chat
    endpoint (``POST /api/automation/chat/stream``).

    Runs the existing ``collect()`` routing decision unchanged, so deterministic
    tool-routing/slot-filling behavior is identical to ``/collect``. Structured
    results (a completed or still-collecting tool call) are delivered as one
    ``done`` event carrying exactly what ``/collect`` already returns for that
    shape — no fake streaming, since the frontend's chip/approve UI needs it
    atomically. Free-form prose (a vision answer or smalltalk) streams
    incrementally via ``chunk`` events, using ``collect()``'s ``on_chunk``
    side-channel to relay text as Gemini itself streams it back (a background
    thread runs the blocking ``collect()`` call and reports each delta through a
    queue, so this generator can ``yield`` them to the HTTP response as they
    arrive rather than waiting for the whole reply to finish). Persists the
    assistant's message server-side once the turn resolves — a deliberate,
    scoped departure from ``/collect``'s "the client persists" contract, since
    streaming makes client-side reconstruction of the final text fragile and
    this endpoint already has the resolved content data. The USER's message is
    left to the caller to persist (as it already does today via
    ``POST /conversations/<id>/messages``, for every turn including ones that
    end up routed through the separate task-orchestrator flow this endpoint
    knows nothing about) — persisting it again here would create a duplicate
    row for the same turn.
    """
    convo = None
    if conversation_id:
        convo = Conversation.objects(id=conversation_id, user_id=str(user.id)).first()

    q: queue.Queue = queue.Queue()
    holder: dict = {}

    def on_chunk(delta: str) -> None:
        q.put(("chunk", delta))

    # Connector code several layers down (token_manager, crypto, base_connector)
    # reads Flask's ``current_app`` directly rather than a passed-in config, so
    # the worker thread needs its own application context pushed -- it has none
    # by default, unlike the request thread this generator runs on. Without
    # this, every connector read/write silently raises "Working outside of
    # application context", which the broad excepts around each connector call
    # (e.g. `_run_both_providers`) swallow into a generic "I couldn't check
    # that right now." for every provider.
    app = current_app._get_current_object()

    def worker() -> None:
        try:
            with app.app_context():
                holder["result"] = collect(
                    user, config, message, state, conversation_id=conversation_id,
                    user_location=user_location, attachment_ids=attachment_ids, timezone=timezone,
                    client_ip=client_ip, on_chunk=on_chunk,
                )
        except Exception as exc:  # noqa: BLE001 — never let a worker crash hang the stream
            log.exception("stream_reply: collect() failed")
            holder["error"] = str(exc)
        finally:
            q.put((_STREAM_SENTINEL, None))

    threading.Thread(target=worker, daemon=True).start()
    log.info(
        "[Orchestrator] Started conversation_id=%s message=%r",
        conversation_id, (message or "")[:80],
    )

    # The first item off the queue tells us, before writing anything else,
    # whether this turn will stream prose (a chunk arrived) or return a
    # structured result straight away (the sentinel arrived with nothing
    # buffered) — so `meta` can be emitted first either way.
    first_kind, first_payload = q.get()
    streamed_any = first_kind is not _STREAM_SENTINEL
    yield "meta", {"reply_mode": "stream" if streamed_any else "structured"}
    log.info(
        "[Assistant] Reply mode=%s conversation_id=%s",
        "stream" if streamed_any else "structured", conversation_id,
    )
    if streamed_any:
        yield "chunk", {"text": first_payload}
        while True:
            kind, payload = q.get()
            if kind is _STREAM_SENTINEL:
                break
            yield "chunk", {"text": payload}

    if "error" in holder:
        yield "error", {"error": "generation_failed",
                        "message": "Something went wrong generating a reply."}
        return

    result = holder.get("result") or {}
    log.info(
        "[Orchestrator] Completed conversation_id=%s reply=%s matched=%s tool=%s",
        conversation_id, result.get("reply"), result.get("matched"), result.get("tool"),
    )

    # Persist BEFORE yielding `done` so the DB row exists by the time the
    # frontend applies the final bubble. Previously save ran after `done`, and
    # the client returned on `done` — a race that left the live UI empty until
    # refresh reloaded from Mongo.
    assistant_message_id = None
    if convo is not None:
        log.info("[Database] Saving assistant message conversation_id=%s", conversation_id)
        assistant_message_id = _persist_assistant_turn(user, convo, result)
        log.info(
            "[Database] Assistant message saved id=%s conversation_id=%s",
            assistant_message_id, conversation_id,
        )

    yield "done", result
    log.info("[Notification] Frontend notified (done) conversation_id=%s", conversation_id)

    if convo is not None:
        yield "saved", {"assistant_message_id": assistant_message_id}
        log.info("[Notification] Frontend notified (saved) id=%s", assistant_message_id)

        # Deferred, never blocking the reply: (re)summarize + re-embed this
        # conversation and propose long-term-memory updates from this turn.
        assistant_text = result.get("message") or result.get("ask") or ""
        threading.Thread(
            target=post_turn_service.run_post_turn_tasks,
            args=(config, user, conversation_id, message, assistant_text),
            daemon=True,
        ).start()
