"""Requirement-collection orchestration for the automation page."""
from __future__ import annotations

import re
from datetime import datetime

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore

from app.automation import (
    calendar_flow,
    conversation_context,
    intent_router,
    intent_schemas,
    llm_extractor,
    location as location_mod,
    slot_filler,
    smalltalk,
    tool_registry,
    vision,
)
from app.integrations.core import permission_policy as pp
from app.integrations.core import scope_registry


def _now(config) -> datetime:
    tz_name = config.get("DEFAULT_TIMEZONE") or "UTC"
    if ZoneInfo is not None:
        try:
            return datetime.now(ZoneInfo(tz_name))
        except Exception:
            pass
    return datetime.now()


_GOOGLE_TASKS_CUES = (
    "my tasks", "my task", "google tasks", "google task",
    "task list", "todo list", "to-do list", "to do list",
    "list tasks", "list task", "show tasks", "show task",
    "create task", "add task", "complete task", "mark task",
)


def _is_google_tasks_specific(message: str) -> bool:
    low = (message or "").lower()
    return any(cue in low for cue in _GOOGLE_TASKS_CUES)


def _fallback_tool_for_unconnected_tasks(user, tool: str | None, message: str) -> str | None:
    if tool not in ("tasks_list_tasks", "tasks_create_task"):
        return tool
    # Either tasks provider connected -> keep the tool; _route_by_connection then
    # points it at whichever (Google Tasks / Microsoft To Do) is connected.
    if pp.has_service(user, "tasks") or pp.has_service(user, "microsoft_todo"):
        return tool
    if not pp.has_service(user, "calendar"):
        return tool
    if _is_google_tasks_specific(message):
        return tool
    return "calendar_list_events"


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
_MICROSOFT_CUES = ("outlook", "microsoft", "office 365", "o365", "via outlook",
                   "hotmail", "teams", "entra", "live.com")
_GOOGLE_CUES = ("gmail", "google", "google mail", "google account", "via google", "hangout")


def _provider_cue(message: str) -> str | None:
    low = (message or "").lower()
    if any(cue in low for cue in _MICROSOFT_CUES):
        return "microsoft"
    if any(cue in low for cue in _GOOGLE_CUES):
        return "google"
    return None


def _route_by_connection(user, tool: str | None, message: str):
    """Point a provider-neutral tool at the connected provider.

    Returns ``(tool, ask_provider)``. ``ask_provider`` is True only when BOTH
    providers are connected for this intent and the message gives no cue -- the
    caller then asks which to use instead of guessing. Unpaired tools (maps,
    weather, OneNote, Teams) pass through unchanged.
    """
    entry = _TWIN_BY_TOOL.get(tool)
    if not entry:
        return tool, False
    google_tool, ms_tool = entry["google"], entry["microsoft"]

    google_ok = pp.has_service(user, entry["google_service"])
    ms_ok = pp.has_service(user, entry["microsoft_service"])

    if google_ok and ms_ok:
        cue = _provider_cue(message)
        if cue == "microsoft":
            return ms_tool, False
        if cue == "google":
            return google_tool, False
        return tool, True  # ambiguous -> ask
    if ms_ok:
        return ms_tool, False
    if google_ok:
        return google_tool, False
    # Neither connected: honour an explicit cue so the connect prompt names the
    # provider the user actually asked for; otherwise leave the tool unchanged.
    cue = _provider_cue(message)
    if cue == "microsoft":
        return ms_tool, False
    if cue == "google":
        return google_tool, False
    return tool, False


def _detect_tool(config, message: str, history: str | None = None) -> str | None:
    """Pick the tool for a brand-new request (calendar rules first, then router/LLM)."""
    cal_tool = calendar_flow.classify_calendar_intent(message)
    if cal_tool:
        low = (message or "").lower()
        if cal_tool == "meet_create_meeting" and not any(k in low for k in calendar_flow.MEET_KEYWORDS):
            return "calendar_create_event"
        return cal_tool

    routed = intent_router.route(message)
    tool = routed["suggestions"][0]["tool"] if routed.get("suggestions") else None

    low = (message or "").lower()
    if tool == "meet_create_meeting" and not any(k in low for k in calendar_flow.MEET_KEYWORDS):
        tool = "calendar_create_event"

    if llm_extractor.is_enabled(config):
        llm = llm_extractor.route(config, message, tool_registry.catalog(), history=history)
        if llm and llm.get("tool") and tool_registry.get_spec(llm["tool"]):
            tool = llm["tool"]

    override = calendar_flow.classify_calendar_intent(message)
    if override:
        if override == "meet_create_meeting" and not any(k in low for k in calendar_flow.MEET_KEYWORDS):
            return "calendar_create_event"
        return override

    return tool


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
        config, schema.intent, schema.public_fields(), collected, asked, message, history=history,
    )
    if llm:
        for name, value in llm.items():
            coerced = _coerce(schema, name, value, now)
            if coerced not in (None, "", [], {}):
                updates[name] = coerced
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


def _resolve_event_payload(
    user,
    tool: str,
    collected: dict,
    payload: dict,
    now: datetime,
    calendar_context: dict,
) -> tuple[dict | None, str | None, dict]:
    action = "cancel" if tool in _CANCEL_TOOLS else "update"
    provider = "microsoft" if tool.startswith("outlook_calendar_") else "google"
    merged = {**collected, **payload}
    resolved, error = calendar_flow.resolve_event_by_title(
        user, merged, now, action=action, calendar_context=calendar_context, provider=provider,
    )
    if resolved:
        return {**payload, **resolved}, None, {**collected, **resolved}
    return None, error, collected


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
}

# Tools where an EMPTY primary field means "here": the query is inherently about
# the user's own position ("where am I").
_HERE_WHEN_BLANK = {"maps_reverse_geocode"}


def _resolve_here(schema, collected: dict, message: str, user_location: dict | None):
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

    # Fill an implicit "here": either the tool is inherently about the user
    # ("where am I"), or the message says so ("weather near me", "from here").
    if not collected.get(primary) and (
        schema.tool in _HERE_WHEN_BLANK or location_mod.message_implies_here(message)
    ):
        collected[primary] = "here"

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


def collect(user, config, message: str, state: dict | None, now: datetime | None = None,
            conversation_id: str | None = None, user_location: dict | None = None,
            attachment_ids: list | None = None) -> dict:
    message = (message or "").strip()
    now = now or _now(config)
    state = state or {}
    user_location = location_mod.normalize_user_location(user_location)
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
        # Read the file with the multimodal model; fall back to an honest note if
        # that isn't available or fails, so the turn never dead-ends.
        row = attached_objs[0]
        answer = None
        if vision.is_enabled(config):
            answer = vision.read_attachment(config, row.file_path, row.content_type, message)
        if answer:
            return {"matched": False, "reply": "attachment_answer",
                    "message": answer, "referenced_attachment": referenced}
        return {"matched": False, "reply": "attachment_unreadable",
                "message": _attachment_unreadable_message(referenced),
                "referenced_attachment": referenced}

    carried_schema = intent_schemas.for_intent(state["intent"]) if state.get("intent") else None
    carried_collected = dict(state.get("collected") or {})
    carried_complete = bool(carried_schema and carried_schema.is_complete(carried_collected))

    if carried_schema and not carried_complete:
        schema, collected, asked = carried_schema, carried_collected, list(state.get("asked") or [])
    else:
        tool = _detect_tool(config, message, history=history_text)
        tool = _fallback_tool_for_unconnected_tasks(user, tool, message)
        tool, ask_provider = _route_by_connection(user, tool, message)
        if ask_provider:
            return {"matched": False, "reply": "clarify_provider",
                    "message": "You have both Google and Microsoft connected. Which should I use "
                               "for this — Google or Microsoft?",
                    "referenced_attachment": referenced}
        schema = intent_schemas.for_tool(tool) if tool else None
        if schema is None:
            chat = smalltalk.reply(message)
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

    if _resolve_here(schema, collected, message, user_location) == "needs_location":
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
            config, schema.intent, questions, collected, message, history=history_text,
        )
        base.update({
            "complete": False,
            "missing_fields": [q["field"] for q in questions],
            "questions": questions,
            "ask": ask,
            "state": _build_state(schema.intent, collected, next_asked, calendar_context),
        })
        return base

    payload = schema.compile(collected, now, config.get("DEFAULT_TIMEZONE"))

    if schema.tool in _RESOLVE_TOOLS:
        resolved, resolve_error, collected = _resolve_event_payload(
            user, schema.tool, collected, payload, now, calendar_context,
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

    base.update({
        "complete": True,
        "missing_fields": [],
        "questions": [],
        "payload": payload,
        "state": _build_state(schema.intent, collected, [], calendar_context),
    })
    return base
