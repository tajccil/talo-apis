"""Executable follow-up suggestion chips for chat (Epic E4 post-tool path).

Every chip must:
- Stay in the same tool family as the just-finished action (no mixing).
- Map to an existing, implemented backend capability.
- Be email **read-only** (never compose/send/reply/forward/archive/delete/…).
- Be short (2–5 words), deduped, max 4.
- Align to the connected mail/calendar/contacts/tasks provider (Gmail vs Outlook).
"""
from __future__ import annotations

import re
from typing import Iterable

from app.automation import intent_router

# Provider twins mirrored from collect_service (kept local to avoid import cycles).
# (google_tool, microsoft_tool, google_service, microsoft_service)
_PROVIDER_TWINS = [
    ("gmail_search_messages", "outlook_mail_search_messages", "gmail", "outlook_mail"),
    ("gmail_list_unread", "outlook_mail_list_unread", "gmail", "outlook_mail"),
    ("gmail_count_messages", "outlook_mail_count_messages", "gmail", "outlook_mail"),
    ("calendar_create_event", "outlook_calendar_create_event", "calendar", "outlook_calendar"),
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

# --- families (context isolation) ------------------------------------------------

_EMAIL_TOOLS = frozenset({
    "gmail_search_messages", "gmail_list_unread", "gmail_count_messages",
    "gmail_list_drafts", "gmail_read_message", "gmail_read_thread",
    "gmail_get_attachment",
    "outlook_mail_search_messages", "outlook_mail_list_unread",
    "outlook_mail_count_messages", "outlook_mail_read_message",
})

_CALENDAR_TOOLS = frozenset({
    "calendar_list_events", "calendar_create_event", "calendar_update_event",
    "calendar_cancel_event", "calendar_find_free_time", "calendar_list_calendars",
    "meet_create_meeting",
    "outlook_calendar_list_events", "outlook_calendar_create_event",
    "outlook_calendar_update_event", "outlook_calendar_cancel_event",
    "outlook_calendar_create_meeting", "outlook_calendar_find_free_time",
})

_CONTACT_TOOLS = frozenset({
    "contacts_list_contacts", "contacts_search_contacts", "contacts_create_contact",
    "contacts_update_contact", "contacts_delete_contact",
    "outlook_contacts_list_contacts", "outlook_contacts_search_contacts",
    "outlook_contacts_create_contact", "outlook_contacts_update_contact",
    "outlook_contacts_delete_contact",
})

_TASK_TOOLS = frozenset({
    "tasks_list_tasks", "tasks_create_task", "tasks_complete_task",
    "tasks_update_task", "tasks_delete_task",
    "microsoft_todo_list_tasks", "microsoft_todo_create_task",
    "microsoft_todo_complete_task", "microsoft_todo_update_task",
    "microsoft_todo_delete_task",
})

_WEATHER_TOOLS = frozenset({"weather_current", "weather_hourly", "weather_forecast"})
_MAPS_TOOLS = frozenset({
    "maps_search_places", "maps_get_directions", "travel_plan_trip",
})

_FAMILY_OF: dict[str, str] = {}
for _t in _EMAIL_TOOLS:
    _FAMILY_OF[_t] = "email"
for _t in _CALENDAR_TOOLS:
    _FAMILY_OF[_t] = "calendar"
for _t in _CONTACT_TOOLS:
    _FAMILY_OF[_t] = "contacts"
for _t in _TASK_TOOLS:
    _FAMILY_OF[_t] = "tasks"
for _t in _WEATHER_TOOLS:
    _FAMILY_OF[_t] = "weather"
for _t in _MAPS_TOOLS:
    _FAMILY_OF[_t] = "maps"

# Tools that must never appear as suggestion *targets* (email writes, etc.).
_FORBIDDEN_TARGET_TOOLS = frozenset({
    "gmail_send_message", "outlook_mail_send_message",
})

# Banned phrases / stems for email-write suggestions (LLM + catalog safety net).
_EMAIL_WRITE_RE = re.compile(
    r"\b("
    r"compose|send(\s+email|\s+mail)?|reply(\s+all)?|forward|"
    r"archive|delete\s+(an?\s+)?(e-?mail|mail|message)|"
    r"save\s+draft|create\s+draft|schedule\s+send|mark\s+(as\s+)?unread|"
    r"move\s+to\s+folder|email\s+this|email\s+them|draft\s+a\s+reply|"
    r"write\s+(an?\s+)?(e-?mail|mail)|mail\s+this"
    r")\b",
    re.I,
)

# Canonical catalog: tool that just ran → chips (already validated for routing).
# Keep 2–5 words; max 4 entries per tool (enforced again at emit time).
_TOOL_SUGGESTIONS: dict[str, list[str]] = {
    # --- Email (READ ONLY) ---
    "gmail_search_messages": [
        "Show unread emails",
        "Show today's emails",
        "Search emails",
        "Read latest email",
    ],
    "gmail_list_unread": [
        "Show today's emails",
        "Search emails",
        "Read latest email",
        "Show older emails",
    ],
    "gmail_count_messages": [
        "Show unread emails",
        "Show today's emails",
        "Search emails",
    ],
    "gmail_list_drafts": [
        "Show unread emails",
        "Search emails",
        "Show today's emails",
    ],
    "gmail_read_message": [
        "Show unread emails",
        "Search emails",
        "Show today's emails",
    ],
    "outlook_mail_search_messages": [
        "Show unread emails",
        "Show today's emails",
        "Search emails",
        "Read latest email",
    ],
    "outlook_mail_list_unread": [
        "Show today's emails",
        "Search emails",
        "Read latest email",
        "Show older emails",
    ],
    "outlook_mail_count_messages": [
        "Show unread emails",
        "Show today's emails",
        "Search emails",
    ],
    # --- Calendar ---
    "calendar_list_events": [
        "Create a new event",
        "Find free time",
        "Edit an event",
        "Delete an event",
    ],
    "calendar_create_event": [
        "View today's calendar",
        "Edit event",
        "Delete event",
        "Create another event",
    ],
    "calendar_update_event": [
        "View today's calendar",
        "Delete event",
        "Create a new event",
    ],
    "calendar_cancel_event": [
        "View today's calendar",
        "Create a new event",
        "Find free time",
    ],
    "calendar_find_free_time": [
        "Create a new event",
        "View today's calendar",
    ],
    "meet_create_meeting": [
        "View today's calendar",
        "Edit event",
        "Delete event",
    ],
    "outlook_calendar_list_events": [
        "Create a new event",
        "Edit an event",
        "Delete an event",
    ],
    "outlook_calendar_create_event": [
        "View today's calendar",
        "Edit event",
        "Delete event",
        "Create another event",
    ],
    "outlook_calendar_update_event": [
        "View today's calendar",
        "Delete event",
        "Create a new event",
    ],
    "outlook_calendar_cancel_event": [
        "View today's calendar",
        "Create a new event",
    ],
    "outlook_calendar_create_meeting": [
        "View today's calendar",
        "Edit event",
        "Delete event",
    ],
    # --- Contacts ---
    "contacts_list_contacts": [
        "Search contact",
        "Create contact",
        "Edit contact",
        "Delete contact",
    ],
    "contacts_search_contacts": [
        "Edit contact",
        "Delete contact",
        "Show all contacts",
        "Create another contact",
    ],
    "contacts_create_contact": [
        "Show all contacts",
        "Search contact",
        "Create another contact",
    ],
    "contacts_update_contact": [
        "Show all contacts",
        "Search contact",
        "Delete contact",
    ],
    "contacts_delete_contact": [
        "Show all contacts",
        "Create contact",
        "Search contact",
    ],
    "outlook_contacts_list_contacts": [
        "Search contact",
        "Create contact",
        "Show all contacts",
    ],
    "outlook_contacts_search_contacts": [
        "Show all contacts",
        "Create another contact",
        "Search contact",
    ],
    "outlook_contacts_create_contact": [
        "Show all contacts",
        "Search contact",
        "Create another contact",
    ],
    # --- Tasks ---
    "tasks_list_tasks": [
        "Create task",
        "Complete task",
        "Edit task",
        "Delete task",
    ],
    "tasks_create_task": [
        "Show pending tasks",
        "Create another task",
        "Complete task",
    ],
    "tasks_complete_task": [
        "Show pending tasks",
        "Create task",
        "Delete task",
    ],
    "tasks_update_task": [
        "Show pending tasks",
        "Complete task",
        "Delete task",
    ],
    "tasks_delete_task": [
        "Show pending tasks",
        "Create task",
    ],
    "microsoft_todo_list_tasks": [
        "Create task",
        "Complete task",
        "Edit task",
        "Delete task",
    ],
    "microsoft_todo_create_task": [
        "Show pending tasks",
        "Create another task",
        "Complete task",
    ],
    "microsoft_todo_complete_task": [
        "Show pending tasks",
        "Create task",
        "Delete task",
    ],
    "microsoft_todo_update_task": [
        "Show pending tasks",
        "Complete task",
        "Delete task",
    ],
    "microsoft_todo_delete_task": [
        "Show pending tasks",
        "Create task",
    ],
    # --- Weather / maps (executable reads) ---
    "weather_current": [
        "Show the forecast",
    ],
    "weather_hourly": [
        "Show the forecast",
        "Show current weather",
    ],
    "weather_forecast": [
        "Show current weather",
    ],
    "maps_search_places": [
        "Get directions there",
        "Show more nearby",
    ],
    "maps_get_directions": [
        "Search places nearby",
    ],
}

# Expected primary tool for catalog phrases (used by tests + validator).
# Contacts update/delete often come from domain routing; intent_router may still
# land on search — validator accepts same-family tools.
_PHRASE_EXPECTED_TOOL: dict[str, str] = {
    "Show unread emails": "gmail_list_unread",
    "Show today's emails": "gmail_search_messages",
    "Search emails": "gmail_search_messages",
    "Read latest email": "gmail_search_messages",
    "Show older emails": "gmail_search_messages",
    "Create a new event": "calendar_create_event",
    "Create another event": "calendar_create_event",
    "Find free time": "calendar_find_free_time",
    "Edit an event": "calendar_update_event",
    "Edit event": "calendar_update_event",
    "Delete an event": "calendar_cancel_event",
    "Delete event": "calendar_cancel_event",
    "View today's calendar": "calendar_list_events",
    "Search contact": "contacts_search_contacts",
    "Create contact": "contacts_create_contact",
    "Create another contact": "contacts_create_contact",
    "Edit contact": "contacts_update_contact",
    "Delete contact": "contacts_delete_contact",
    "Show all contacts": "contacts_list_contacts",
    "Create task": "tasks_create_task",
    "Create another task": "tasks_create_task",
    "Complete task": "tasks_complete_task",
    "Edit task": "tasks_update_task",
    "Delete task": "tasks_delete_task",
    "Show pending tasks": "tasks_list_tasks",
    "Show the forecast": "weather_forecast",
    "Show current weather": "weather_current",
    "Get directions there": "maps_get_directions",
    "Show more nearby": "maps_search_places",
    "Search places nearby": "maps_search_places",
}

# Near-duplicate stems → keep first only.
_DEDUP_STEMS = (
    (re.compile(r"\b(search|find)\b.*\b(e-?mails?|mails?)\b", re.I), "search_email"),
    (re.compile(r"\b(show|list|read)\b.*\bunread\b", re.I), "unread"),
    (re.compile(r"\b(show|list)\b.*\btoday\b.*\b(e-?mails?|mails?)\b", re.I), "today_email"),
    (re.compile(r"\b(create|add|new)\b.*\bevent\b", re.I), "create_event"),
    (re.compile(r"\b(edit|update|change)\b.*\bevent\b", re.I), "edit_event"),
    (re.compile(r"\b(delete|cancel|remove)\b.*\bevent\b", re.I), "delete_event"),
    (re.compile(r"\b(create|add|new)\b.*\bcontact\b", re.I), "create_contact"),
    (re.compile(r"\b(edit|update)\b.*\bcontact\b", re.I), "edit_contact"),
    (re.compile(r"\b(delete|remove)\b.*\bcontact\b", re.I), "delete_contact"),
    (re.compile(r"\b(search|find)\b.*\bcontact\b", re.I), "search_contact"),
    (re.compile(r"\b(show|list|all)\b.*\bcontacts?\b", re.I), "list_contacts"),
    (re.compile(r"\b(create|add|new)\b.*\btask\b", re.I), "create_task"),
    (re.compile(r"\b(complete|finish|done)\b.*\btask\b", re.I), "complete_task"),
    (re.compile(r"\b(edit|update|rename)\b.*\btask\b", re.I), "edit_task"),
    (re.compile(r"\b(delete|remove)\b.*\btask\b", re.I), "delete_task"),
    (re.compile(r"\b(show|list|pending)\b.*\btasks?\b", re.I), "list_tasks"),
    (re.compile(r"\bfree\s+time\b", re.I), "free_time"),
    (re.compile(r"\btoday'?s?\s+calendar\b|\bview\b.*\bcalendar\b", re.I), "view_calendar"),
)


def family_for_tool(tool: str | None) -> str | None:
    return _FAMILY_OF.get(tool or "")


def provider_side_for_tool(tool: str | None) -> str | None:
    """``google`` / ``microsoft`` when ``tool`` is a twin, else None."""
    entry = _TWIN_BY_TOOL.get(tool or "")
    if not entry:
        return None
    if tool == entry["microsoft"]:
        return "microsoft"
    if tool == entry["google"]:
        return "google"
    return None


def align_tool_for_connections(
    tool: str | None,
    *,
    user=None,
    preferred_provider: str | None = None,
) -> str | None:
    """Map a twin tool to the connected / preferred provider variant.

    Only Gmail connected → Google tools. Only Outlook connected → Microsoft tools.
    Both → preferred_provider when set, else keep ``tool`` (active conversation tool).
    """
    if not tool:
        return tool
    entry = _TWIN_BY_TOOL.get(tool)
    if not entry:
        return tool

    google_ok = ms_ok = None
    if user is not None:
        from app.integrations.core import permission_policy as pp

        google_ok = pp.has_service(user, entry["google_service"])
        ms_ok = pp.has_service(user, entry["microsoft_service"])
        if google_ok and not ms_ok:
            return entry["google"]
        if ms_ok and not google_ok:
            return entry["microsoft"]
        if google_ok and ms_ok:
            if preferred_provider == "microsoft":
                return entry["microsoft"]
            if preferred_provider == "google":
                return entry["google"]
            return tool
        return tool

    if preferred_provider == "microsoft":
        return entry["microsoft"]
    if preferred_provider == "google":
        return entry["google"]
    return tool


def word_count(text: str) -> int:
    return len([w for w in re.split(r"\s+", (text or "").strip()) if w])


def _dedup_key(text: str) -> str:
    low = (text or "").strip().lower()
    for pattern, key in _DEDUP_STEMS:
        if pattern.search(low):
            return key
    return re.sub(r"[^a-z0-9]+", " ", low).strip()


def resolve_suggestion_tool(phrase: str) -> str | None:
    """Best tool intent_router would pick for ``phrase``, or None."""
    routed = intent_router.route(phrase or "", limit=3)
    suggestions = routed.get("suggestions") or []
    if not suggestions:
        return None
    return suggestions[0].get("tool")


def _contact_domain_tool(phrase: str) -> str | None:
    """Mirror collect_service contact domain routing for chip validation."""
    from app.automation import domain_router, slot_filler

    if not domain_router.is_contacts(phrase):
        return None
    low = phrase or ""
    if re.search(r"\b(delete|remove|drop|erase|forget)\b", low, re.I):
        return "contacts_delete_contact"
    if re.search(r"\b(update|change|edit|modify|correct|fix|set|rename)\b", low, re.I):
        return "contacts_update_contact"
    if re.search(r"\b(create|save|new)\b", low, re.I) or (
        re.search(r"\badd\b", low, re.I) and domain_router._CONTACT_NOUN_RE.search(low)
    ):
        return "contacts_create_contact"
    # Explicit search beats list.
    if re.search(r"\b(search|find|lookup|look\s*up)\b", low, re.I):
        return "contacts_search_contacts"
    if domain_router._CONTACT_NOUN_RE.search(low) and re.search(
        r"\b(list|show|display|all|my|what|which|who|how\s+many)\b", low, re.I,
    ):
        return "contacts_list_contacts"
    return (
        "contacts_search_contacts"
        if slot_filler.extract_person_query(phrase)
        else "contacts_list_contacts"
    )


def resolved_tool_for_phrase(
    phrase: str,
    *,
    user=None,
    preferred_provider: str | None = None,
    context_tool: str | None = None,
) -> str | None:
    """Tool a chip would hit (intent_router + provider alignment)."""
    contact_tool = _contact_domain_tool(phrase)
    tool = contact_tool or resolve_suggestion_tool(phrase)
    if not tool:
        return None
    # Prefer the provider side of the just-finished tool when both are possible.
    preferred = preferred_provider or provider_side_for_tool(context_tool)
    return align_tool_for_connections(tool, user=user, preferred_provider=preferred)


def is_email_write_suggestion(text: str) -> bool:
    return bool(_EMAIL_WRITE_RE.search(text or ""))


def is_executable_suggestion(
    phrase: str,
    *,
    context_tool: str | None,
    user=None,
    preferred_provider: str | None = None,
) -> bool:
    """True when the phrase is short, non-write-email, and routes in-family."""
    text = (phrase or "").strip()
    if not text:
        return False
    wc = word_count(text)
    if wc < 2 or wc > 5:
        return False
    if is_email_write_suggestion(text):
        return False
    preferred = preferred_provider or provider_side_for_tool(context_tool)
    target = resolved_tool_for_phrase(
        text, user=user, preferred_provider=preferred, context_tool=context_tool,
    )
    if not target or target in _FORBIDDEN_TARGET_TOOLS:
        return False
    ctx_family = family_for_tool(context_tool)
    tgt_family = family_for_tool(target)
    if ctx_family and tgt_family and ctx_family != tgt_family:
        return False
    # When we have no context tool (prose follow-ups), still ban email writes
    # and require a known family.
    if not ctx_family and not tgt_family:
        return False
    return True


def catalog_for_tool(
    tool: str | None,
    *,
    user=None,
    preferred_provider: str | None = None,
) -> list[str]:
    aligned = align_tool_for_connections(
        tool, user=user, preferred_provider=preferred_provider,
    )
    if not aligned:
        return []
    return list(_TOOL_SUGGESTIONS.get(aligned) or [])


def finalize_suggestions(
    phrases: Iterable[str],
    *,
    context_tool: str | None,
    limit: int = 4,
    user=None,
    preferred_provider: str | None = None,
) -> list[str]:
    """Filter, dedupe, and cap suggestion chips."""
    aligned = align_tool_for_connections(
        context_tool, user=user, preferred_provider=preferred_provider,
    )
    out: list[str] = []
    seen: set[str] = set()
    for raw in phrases:
        text = (raw or "").strip()
        if not text:
            continue
        if not is_executable_suggestion(
            text, context_tool=aligned, user=user, preferred_provider=preferred_provider,
        ):
            continue
        key = _dedup_key(text)
        if key in seen:
            continue
        seen.add(key)
        out.append(text)
        if len(out) >= limit:
            break
    return out


def audit_catalog() -> list[dict]:
    """Machine-readable audit rows for every catalog chip."""
    rows = []
    for tool, phrases in sorted(_TOOL_SUGGESTIONS.items()):
        side = provider_side_for_tool(tool)
        for phrase in phrases:
            resolved = resolved_tool_for_phrase(
                phrase, preferred_provider=side, context_tool=tool,
            )
            expected = _PHRASE_EXPECTED_TOOL.get(phrase)
            if expected and side:
                expected = align_tool_for_connections(
                    expected, preferred_provider=side,
                )
            supported = is_executable_suggestion(
                phrase, context_tool=tool, preferred_provider=side,
            )
            rows.append({
                "context_tool": tool,
                "suggestion": phrase,
                "family": family_for_tool(tool),
                "expected_tool": expected,
                "resolved_tool": resolved,
                "supported": supported,
                "action": "keep" if supported else "remove",
            })
    return rows
