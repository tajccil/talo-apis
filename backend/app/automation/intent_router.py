"""Deterministic, dependency-free intent router.

Maps a natural-language instruction to candidate tools and a best-effort set of
extracted parameters. It is intentionally rule-based so the app works without any
external LLM; the same interface can later be backed by an LLM by replacing
`route()` -- callers only depend on the returned shape.
"""
from __future__ import annotations

import re

# (keywords -> tool). First match wins per phrase; multiple suggestions returned.
_RULES = [
    (("unread",), "gmail_list_unread"),
    (("draft",), "gmail_create_draft"),
    # Reading the calendar ("what do I have today", "my agenda") must be matched
    # BEFORE the create/schedule rules below, so "my schedule today" lists events
    # instead of trying to create one. Kept specific to avoid false positives
    # (e.g. NOT ("what","today"), which would steal "what's the weather today").
    (("agenda",), "calendar_list_events"),
    (("upcoming",), "calendar_list_events"),
    (("my", "schedule"), "calendar_list_events"),
    (("schedule", "today"), "calendar_list_events"),
    (("what", "have"), "calendar_list_events"),
    (("list", "event"), "calendar_list_events"),
    (("show", "event"), "calendar_list_events"),
    (("on", "my", "calendar"), "calendar_list_events"),
    (("calendar", "today"), "calendar_list_events"),
    # Cancel/delete must beat generic "meeting" / "schedule" create rules.
    (("cancel", "meeting"), "calendar_cancel_event"),
    (("cancel", "event"), "calendar_cancel_event"),
    (("delete", "meeting"), "calendar_cancel_event"),
    (("delete", "event"), "calendar_cancel_event"),
    (("remove", "meeting"), "calendar_cancel_event"),
    (("remove", "event"), "calendar_cancel_event"),
    (("cancel", "appointment"), "calendar_cancel_event"),
    (("reschedule",), "calendar_update_event"),
    (("move", "meeting"), "calendar_update_event"),
    (("move", "event"), "calendar_update_event"),
    (("change", "meeting"), "calendar_update_event"),
    (("update", "event"), "calendar_update_event"),
    (("rename", "meeting"), "calendar_update_event"),
    (("am", "free"), "calendar_find_free_time"),
    (("free", "at"), "calendar_find_free_time"),
    (("which", "calendars"), "calendar_list_calendars"),
    (("list", "calendars"), "calendar_list_calendars"),
    (("schedule", "meeting"), "meet_create_meeting"),
    (("meeting",), "meet_create_meeting"),
    (("meet",), "meet_create_meeting"),
    (("create", "event"), "calendar_create_event"),
    (("add", "event"), "calendar_create_event"),
    (("new", "event"), "calendar_create_event"),
    (("calendar", "event"), "calendar_create_event"),
    (("book", "event"), "calendar_create_event"),
    (("set", "event"), "calendar_create_event"),
    (("schedule",), "calendar_create_event"),
    (("send", "email"), "gmail_send_message"),
    (("send", "mail"), "gmail_send_message"),
    (("email",), "gmail_search_messages"),
    (("mail",), "gmail_search_messages"),
    (("create", "contact"), "contacts_create_contact"),
    (("contact",), "contacts_search_contacts"),
    (("free", "slot"), "calendar_find_free_time"),
    (("free", "time"), "calendar_find_free_time"),
    (("availability",), "calendar_find_free_time"),
    (("calendar",), "calendar_list_events"),
    (("create", "task"), "tasks_create_task"),
    (("task",), "tasks_list_tasks"),
    (("forecast",), "weather_forecast"),
    (("weather",), "weather_current"),
    (("temperature",), "weather_current"),
    (("nearby",), "maps_search_places"),
    (("near", "me"), "maps_search_places"),
    (("places",), "maps_search_places"),
    (("distance",), "maps_get_directions"),
    (("directions",), "maps_get_directions"),
    (("how", "far"), "maps_get_directions"),
    (("route",), "maps_get_directions"),
    (("where", "am", "i"), "maps_reverse_geocode"),
    (("my", "location"), "maps_reverse_geocode"),
    (("current", "location"), "maps_reverse_geocode"),
]


def _extract_params(tool: str, text: str) -> dict:
    params: dict = {}
    if tool == "gmail_search_messages":
        params["query"] = text
    elif tool == "maps_search_places":
        m = re.search(r"(?:near|nearby|around)\s+(.+)", text, re.I)
        params["query"] = (m.group(1).strip() if m else text)
    elif tool == "maps_get_directions":
        m = re.search(r"(?:from|between)\s+(.+?)\s+(?:to|and)\s+(.+)", text, re.I)
        if m:
            params["origin"] = m.group(1).strip()
            params["destination"] = m.group(2).strip()
    elif tool in ("weather_current", "weather_forecast"):
        m = re.search(r"(?:weather|forecast|temperature)\b.*?\b(?:in|at|for)\s+(.+)", text, re.I)
        if m:
            params["location"] = m.group(1).strip(" ?.")
    return params


def route(text: str, limit: int = 3) -> dict:
    lowered = (text or "").lower()
    suggestions = []
    seen = set()
    for keywords, tool in _RULES:
        if all(k in lowered for k in keywords) and tool not in seen:
            seen.add(tool)
            suggestions.append({
                "tool": tool,
                "matched_keywords": list(keywords),
                "params": _extract_params(tool, text),
            })
        if len(suggestions) >= limit:
            break
    return {
        "instruction": text,
        "suggestions": suggestions,
        "matched": bool(suggestions),
    }
