"""Requirement-collection orchestration for the automation page."""
from __future__ import annotations

import logging
import queue
import re
import threading
from datetime import datetime
from typing import Callable

from flask import current_app

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore

from app.automation import (
    attachment_qa,
    calendar_flow,
    chat_reply,
    conflict_check,
    conversation_context,
    event_resolution,
    gmail_query,
    intent_router,
    intent_schemas,
    knowledge_reply,
    llm_extractor,
    location as location_mod,
    slot_filler,
    smalltalk,
    tool_registry,
    vision,
)
from app.integrations.core import permission_policy as pp
from app.integrations.core import scope_registry
from app.models.chat_message import CONTENT_TEXT, ROLE_ASSISTANT, MessageContent
from app.models.conversation import Conversation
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


def _summarize_read(result: dict) -> str:
    """One short plain-language fragment for a raw connector read result, used
    only by the "both" merge below (the frontend does its own, richer version
    of this for the normal single-provider path via `sentenceFromResult`)."""
    if not isinstance(result, dict):
        return "nothing to show."
    events = result.get("events")
    if isinstance(events, list):
        if not events:
            return "nothing on the calendar."
        if len(events) == 1:
            return f"{events[0].get('summary') or 'an event'}."
        titles = ", ".join((e.get("summary") or "an event") for e in events[:5])
        return f"{len(events)} events — {titles}."
    messages = result.get("messages")
    if isinstance(messages, list):
        if not messages:
            return "no matching emails."
        if len(messages) == 1:
            return f"{messages[0].get('subject') or '(no subject)'}."
        subjects = ", ".join((m.get("subject") or "(no subject)") for m in messages[:5])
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


def _detect_tool(config, message: str, history: str | None = None,
                  now: datetime | None = None) -> str | None:
    """Pick the tool (or intent) for a brand-new request.

    Calendar rules run first, then the keyword router, then the LLM. May return
    an intent name where intents share a tool — see ``intent_schemas.resolve``.
    """
    # Recall/aggregate questions ("what did Sarah ask me yesterday?", "everything
    # about John", "what emails do I have from Microsoft") are answered from the
    # knowledge base, not a live connector. Checked FIRST so the calendar
    # classifier's broad "what do I have …" rule can't hijack a mail/recall query
    # into an empty-calendar answer. The patterns are recall-anchored (never match
    # an action like "send an email"), and the whole path is gated on
    # KNOWLEDGE_SYNC_ENABLED so it's inert until the feature is on.
    knowledge_enabled = bool(config.get("KNOWLEDGE_SYNC_ENABLED"))
    if knowledge_enabled and intent_router.knowledge_query_match(message):
        return "knowledge_query"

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
            tool = llm["tool"]

    override = calendar_flow.classify_calendar_intent(message)
    if override:
        return _demote_meet(override, message)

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


def _extract(config, schema, collected, asked, message, now, history: str | None = None) -> dict:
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
        updates = dict(slot_filler.extract_update_event(message, collected, asked, now))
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


def _resolve_task_by_title(user, provider: str, title: str) -> tuple[str | None, str | None]:
    """Return (task_id, error). Lists the provider's tasks and matches by title."""
    if provider == "microsoft":
        from app.integrations.microsoft import registry as ms_registry
        conn = ms_registry.get_connector("microsoft_todo", user)
    else:
        from app.integrations.google import registry as google_registry
        conn = google_registry.get_connector("tasks", user)
    tasks = (conn.execute_read_action("list_tasks", {}) or {}).get("tasks") or []
    match = _pick_task(tasks, title)
    if match:
        return match["id"], None
    if not tasks:
        return None, "You have no tasks to act on right now."
    names = ", ".join(f'"{t.get("title") or "Untitled"}"' for t in tasks[:4])
    suffix = "…" if len(tasks) > 4 else ""
    return None, f'I could not find a task matching "{title}". Your tasks: {names}{suffix}.'


def _resolve_task_payload(user, tool: str, collected: dict, payload: dict):
    """Resolve payload's task by title -> task_id. Returns (payload, error)."""
    provider = "microsoft" if tool.startswith("microsoft_todo_") else "google"
    if payload.get("task_id"):
        return payload, None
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
_DEFAULT_TO_HERE_IF_AVAILABLE = {"weather_current", "weather_forecast"}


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
    result = _collect_impl(
        user, config, message, state, now=now, conversation_id=conversation_id,
        user_location=user_location, attachment_ids=attachment_ids, timezone=timezone,
        client_ip=client_ip, on_chunk=on_chunk,
    )
    _attach_followups(user, config, message, conversation_id, result)
    return result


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
        )
        if suggestions:
            result["suggestions"] = suggestions
    except Exception:  # noqa: BLE001 — suggestions are optional; never break the reply
        log.exception("collect: follow-up suggestion generation failed")


def _collect_impl(user, config, message: str, state: dict | None, now: datetime | None = None,
                  conversation_id: str | None = None, user_location: dict | None = None,
                  attachment_ids: list | None = None, timezone: str | None = None,
                  client_ip: str | None = None,
                  on_chunk: Callable[[str], None] | None = None) -> dict:
    message = (message or "").strip()
    now = now or _now(config, timezone)
    state = state or {}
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

    carried_schema = intent_schemas.for_intent(state["intent"]) if state.get("intent") else None
    carried_collected = dict(state.get("collected") or {})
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
    mid_collection = bool(carried_schema and (not carried_complete or resuming_resolution or resuming_conflict))

    # If the user is asking about a file they uploaded (e.g. "what's in this?"),
    # read it with Gemini and answer — instead of falling through to intent
    # routing, which would misfire (a content question isn't a Gmail search).
    # Skipped while mid-way through collecting details for another action.
    if not mid_collection and not resuming_provider:
        target = conversation_context.attachment_query_target(message, user, conversation_id)
        if target is not None:
            reply = attachment_qa.answer(config, target, message, history=history_text)
            return {
                "matched": False,
                "reply": "attachment",
                "message": reply or attachment_qa.unavailable_message(target),
                "referenced_attachment": target.to_public_dict(),
            }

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
            if cue == "both" and entry and tool_registry.get_spec(base_tool) \
                    and tool_registry.get_spec(base_tool).mode != "read":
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

    if resuming_provider:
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
                # Not an answer to the prompt at all (e.g. "make it 6pm instead") --
                # drop the stale prompt and let normal field extraction below pick
                # up whatever new information the message actually contains; the
                # conflict check re-runs naturally against the new proposed time.
                calendar_context.pop("pending_conflict", None)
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
            switch_tool = _demote_meet(calendar_flow.classify_calendar_intent(message), message)
            if switch_tool and switch_tool != schema.tool:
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
        tool = _detect_tool(config, message, history=history_text, now=now)
        # Knowledge-answer path: recall questions answer from the cross-app
        # knowledge base (a terminal, non-tool reply like the smalltalk fallback
        # below — never injected into slot-filling). On empty/failed KB answer,
        # fall through to normal routing.
        if tool == "knowledge_query":
            answer, kdebug = _answer_from_knowledge(config, user, conversation_id, message, on_chunk)
            if answer:
                return {"matched": False, "reply": "knowledge_reply", "message": answer,
                        "referenced_attachment": referenced, **kdebug}
            tool = None
        tool = _fallback_tool_for_unconnected_tasks(user, tool, message)
        tool, ask_provider, provider = _route_by_connection(
            user, tool, message, preferred=_recall_provider(conversation_id))
        # Remember a concrete provider choice so this conversation never re-asks.
        _remember_provider(conversation_id, provider)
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
        same_intent = carried_schema is not None and schema.intent == carried_schema.intent
        if same_intent:
            collected, asked = carried_collected, list(state.get("asked") or [])
        else:
            collected, asked = {}, []
            if schema.extractor not in ("calendar", "none"):
                collected = _seed_from_router(message, tool, schema)
            if schema.tool in _RESOLVE_TOOLS:
                collected = calendar_flow.seed_from_calendar_context(
                    collected, calendar_context, schema.tool,
                )

    spec = tool_registry.get_spec(schema.tool)
    connector_key = spec.connector_key if spec else None

    if connector_key and not pp.service_available(config, connector_key):
        return {"matched": False, "reply": "unavailable",
                "message": smalltalk.unavailable_reply(connector_key),
                "referenced_attachment": referenced}

    updates = _extract(config, schema, collected, asked, message, now, history=history_text)
    collected = _merge(collected, updates)

    # The optional "anyone else?" round closes only on an explicit decline. Any
    # other reply re-asks: completing here books the meeting and emails everyone
    # invited, which is far worse than one more question.
    if "attendees_done" in asked and slot_filler.is_decline(message):
        collected["attendees_done"] = True

    # Gmail search: translate the plain-English request ("mails I got today",
    # "unread from Amazon") into real Gmail operators. Without this the whole
    # sentence is used as a literal full-text query and matches nothing.
    if schema.tool == "gmail_search_messages":
        collected["query"] = gmail_query.build_gmail_query(message, now)

    if _resolve_here(schema, collected, message, user_location,
                     config=config, client_ip=client_ip) == "needs_location":
        return {"matched": False, "reply": "needs_location",
                "message": "To answer that from your current location, I need to use your "
                           "location. Please allow location access and try again.",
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
        ),
        "referenced_attachment": referenced,
    }

    if not schema.is_complete(collected):
        questions = schema.questions_for(collected)
        next_asked = [f for q in questions for f in q.get("fields", [q["field"]])]
        ask = llm_extractor.phrase_question(
            config, schema.intent, questions, collected, message, history=history_text, now=now,
        )
        base.update({
            "complete": False,
            "missing_fields": [q["field"] for q in questions],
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

    # Resolve a task's title -> id, but only when connected (the list call needs a
    # live connection; an unconnected user just gets the connect prompt instead).
    if schema.tool in _TASK_RESOLVE_TOOLS and base["connected"]:
        resolved, resolve_error = _resolve_task_payload(user, schema.tool, collected, payload)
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

    # The first item off the queue tells us, before writing anything else,
    # whether this turn will stream prose (a chunk arrived) or return a
    # structured result straight away (the sentinel arrived with nothing
    # buffered) — so `meta` can be emitted first either way.
    first_kind, first_payload = q.get()
    streamed_any = first_kind is not _STREAM_SENTINEL
    yield "meta", {"reply_mode": "stream" if streamed_any else "structured"}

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
    yield "done", result

    if convo is not None:
        assistant_message_id = _persist_assistant_turn(user, convo, result)
        yield "saved", {"assistant_message_id": assistant_message_id}

        # Deferred, never blocking the reply: (re)summarize + re-embed this
        # conversation and propose long-term-memory updates from this turn.
        assistant_text = result.get("message") or result.get("ask") or ""
        threading.Thread(
            target=post_turn_service.run_post_turn_tasks,
            args=(config, user, conversation_id, message, assistant_text),
            daemon=True,
        ).start()
