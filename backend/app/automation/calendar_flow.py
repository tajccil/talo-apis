"""Shared calendar intent classification, event resolution, and chat context."""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Literal

from app.automation import slot_filler
from app.integrations.google import registry as google_registry

MEET_KEYWORDS = (
    "google meet", "meet link", "video call", "video meeting",
    "video conference", "hangout", "zoom", "conference call",
)

CALENDAR_NOUNS = ("meeting", "event", "appointment", "calendar", "call")
CANCEL_WORDS = ("cancel", "delete", "remove", "drop")
UPDATE_WORDS = ("reschedule", "move", "rename", "change", "update", "shift", "postpone")
FREE_WORDS = ("free", "availability", "available", "busy")
LIST_WORDS = ("agenda", "upcoming", "schedule", "what do i have", "what's on", "whats on", "show me", "list")

_THAT_ONE = re.compile(
    r"\b(that one|that meeting|that event|the one|this one|it)\b", re.I
)


def classify_calendar_intent(message: str) -> str | None:
    """Return a calendar tool name when the message is clearly calendar-related."""
    low = (message or "").lower()

    # "delete/complete/update ... task" is the Tasks domain, not calendar. Let the
    # cancel/update branches below skip it so the router's task rules can win.
    task_context = "task" in low

    if any(w in low for w in CANCEL_WORDS) and not task_context:
        if any(n in low for n in CALENDAR_NOUNS):
            return "calendar_cancel_event"
        # "cancel testing talo" / "delete standup" — verb + event name, no noun required.
        if re.search(r"\b(?:cancel|delete|remove|drop)\s+\S", low):
            return "calendar_cancel_event"

    if any(w in low for w in UPDATE_WORDS) and not task_context:
        has_time = bool(re.search(r"\b\d", low)) or any(
            w in low for w in ("tomorrow", "today", "noon", "morning", "afternoon", "evening", " am", " pm")
        )
        if any(n in low for n in CALENDAR_NOUNS) or has_time:
            return "calendar_update_event"

    if (
        any(w in low for w in FREE_WORDS)
        or "am i free" in low
        or "free at" in low
        or "free slot" in low
        or "find a slot" in low
    ):
        return "calendar_find_free_time"

    if "which calendars" in low or "list calendars" in low or "my calendars" in low:
        return "calendar_list_calendars"

    if any(k in low for k in MEET_KEYWORDS) or (
        "meet" in low and ("with" in low or "@" in low)
    ):
        return "meet_create_meeting"

    if any(w in low for w in ("create", "add", "book", "schedule", "set", "new")) and any(
        n in low for n in CALENDAR_NOUNS
    ):
        return "calendar_create_event"

    if any(
        phrase in low
        for phrase in (
            "what do i have", "what do we have",
            "what's on my calendar", "whats on my calendar",
            "on my calendar", "my schedule", "my agenda", "list events",
            "show events", "upcoming events",
        )
    ) or (any(w in low for w in LIST_WORDS) and "calendar" in low):
        return "calendar_list_events"

    if any(w in low for w in ("tomorrow", "today", "this week", "next week")) and any(
        w in low for w in ("have", "on", "calendar", "agenda")
    ):
        return "calendar_list_events"

    return None


def calendar_context_from_state(state: dict | None) -> dict:
    if not state:
        return {}
    ctx = state.get("calendar_context")
    return dict(ctx) if isinstance(ctx, dict) else {}


def seed_from_calendar_context(collected: dict, calendar_context: dict, tool: str) -> dict:
    """Pre-fill date/title from prior list when starting cancel/update."""
    out = dict(collected or {})
    if tool not in ("calendar_cancel_event", "calendar_update_event",
                    "outlook_calendar_cancel_event", "outlook_calendar_update_event"):
        return out

    window = calendar_context.get("lastWindow") or {}
    if not out.get("startDate") and window.get("startDate"):
        out["startDate"] = window["startDate"]
    if not out.get("range") and window.get("range"):
        out["range"] = window["range"]
    return out


def try_resolve_from_last_events(collected: dict, calendar_context: dict) -> dict | None:
    """Fast path: match title against events from the last list read."""
    title = (collected.get("title") or "").strip()
    if not title:
        return None

    events = calendar_context.get("lastEvents") or []
    if not events:
        return None

    low = title.lower()
    if _THAT_ONE.search(low) and len(events) == 1:
        e = events[0]
        return {
            "event_id": e.get("id"),
            "title": e.get("summary"),
            "calendar_id": "primary",
        }

    exact = [e for e in events if (e.get("summary") or "").lower() == low]
    if len(exact) == 1:
        e = exact[0]
        return {"event_id": e.get("id"), "title": e.get("summary"), "calendar_id": "primary"}

    partial = [e for e in events if low in (e.get("summary") or "").lower()]
    if len(partial) == 1:
        e = partial[0]
        return {"event_id": e.get("id"), "title": e.get("summary"), "calendar_id": "primary"}

    return None


def _search_window(collected: dict, now: datetime) -> tuple[datetime, datetime]:
    start = now - timedelta(days=7)
    end = now + timedelta(days=60)
    if collected.get("startDate"):
        try:
            y, mo, d = (int(x) for x in str(collected["startDate"]).split("-"))
            start = datetime(y, mo, d, 0, 0, 0, tzinfo=now.tzinfo)
            span = 7 if collected.get("range") == "week" else 1
            end = start + timedelta(days=span)
        except (ValueError, TypeError):
            pass
    return start, end


def _pick_event(events: list[dict], title: str) -> dict | None:
    if not events:
        return None
    low = title.lower()
    exact = [e for e in events if (e.get("summary") or "").lower() == low]
    if len(exact) == 1:
        return exact[0]
    partial = [e for e in events if low in (e.get("summary") or "").lower()]
    if len(partial) == 1:
        return partial[0]
    if len(events) == 1:
        return events[0]
    return None


def _list_events_for_resolution(user, provider: str, collected: dict, now: datetime, title: str) -> list[dict]:
    """List candidate events from the provider whose event we are resolving.

    Outlook events key on ``title``/``id``; we expose ``summary`` alongside so
    ``_pick_event`` and the ambiguity message (which read ``summary``) work
    unchanged across both providers.
    """
    start, end = _search_window(collected, now)
    if provider == "microsoft":
        from app.integrations.microsoft import registry as ms_registry
        conn = ms_registry.get_connector("outlook_calendar", user)
        resp = conn.execute_read_action("list_events", {
            "start": start.isoformat(), "end": end.isoformat(),
        })
        return [{**e, "summary": e.get("title")} for e in (resp.get("events") or [])]
    conn = google_registry.get_connector("calendar", user)
    resp = conn.execute_read_action("list_events", {
        "time_min": start.isoformat(),
        "time_max": end.isoformat(),
        "query": title,
        "max_results": 20,
    })
    return resp.get("events") or []


def resolve_event_by_title(
    user,
    collected: dict,
    now: datetime,
    *,
    action: Literal["cancel", "update"] = "cancel",
    calendar_context: dict | None = None,
    provider: str = "google",
) -> tuple[dict | None, str | None]:
    """Resolve event_id from title; uses lastEvents cache when possible.

    ``provider`` selects which calendar to search -- "google" or "microsoft" --
    so an Outlook cancel/update resolves against the Outlook calendar.
    """
    collected = collected or {}
    calendar_context = calendar_context or {}

    if collected.get("event_id"):
        return {
            "event_id": collected["event_id"],
            "calendar_id": collected.get("calendar_id") or "primary",
            "title": collected.get("title"),
        }, None

    from_cache = try_resolve_from_last_events(collected, calendar_context)
    if from_cache and from_cache.get("event_id"):
        return from_cache, None

    title = (collected.get("title") or "").strip()
    if not title:
        return None, None

    events = _list_events_for_resolution(user, provider, collected, now, title)
    match = _pick_event(events, title)
    verb = "cancel" if action == "cancel" else "update"

    if match is None:
        if not events:
            return None, f'I could not find an event matching "{title}" on your calendar.'
        names = ", ".join(f'"{e.get("summary") or "Untitled"}"' for e in events[:4])
        suffix = "…" if len(events) > 4 else ""
        return None, (
            f'I found several events matching "{title}" ({names}{suffix}). '
            f"Please be more specific about which one to {verb}."
        )

    return {
        "event_id": match["id"],
        "calendar_id": collected.get("calendar_id") or "primary",
        "title": match.get("summary") or title,
    }, None


def build_calendar_context(
    intent: str,
    collected: dict,
    result: dict | None,
) -> dict:
    """Build context blob to persist after a calendar list read.

    Handles both the Google (``list_events``, events keyed on ``summary``/
    ``start``) and Outlook (``list_events_outlook``, keyed on ``title``/
    ``start_time``) list intents, so a "cancel that meeting" follow-up resolves
    from the cache regardless of provider.
    """
    ctx: dict = {}
    if intent in ("list_events", "list_events_outlook") and result:
        events = result.get("events") or []
        ctx["lastIntent"] = intent
        ctx["lastWindow"] = {
            "startDate": collected.get("startDate"),
            "range": collected.get("range") or "day",
        }
        ctx["lastEvents"] = [
            {
                "id": e.get("id"),
                "summary": e.get("summary") or e.get("title"),
                "start": e.get("start") or e.get("start_time"),
            }
            for e in events[:20]
        ]
    return ctx


def state_with_calendar_context(
    intent: str,
    collected: dict,
    asked: list,
    calendar_context: dict,
) -> dict:
    return {
        "intent": intent,
        "collected": collected,
        "asked": asked,
        "calendar_context": calendar_context,
    }


def enrich_execute_response(
    tool: str,
    params: dict,
    result: dict | None,
    prior_state: dict | None,
) -> dict | None:
    """Return collect state to preserve after a calendar read execute."""
    if not result:
        return None
    if tool == "calendar_list_events":
        intent = "list_events"
        collected = {
            "startDate": _date_from_time_min(params.get("time_min")),
            "range": "week" if _is_week_window(params) else "day",
        }
    elif tool == "outlook_calendar_list_events":
        intent = "list_events_outlook"
        collected = {
            "startDate": _date_from_time_min(params.get("start") or params.get("time_min")),
            "range": "day",
        }
    else:
        return None
    ctx = build_calendar_context(intent, collected, result)
    if not ctx:
        return None
    return state_with_calendar_context(intent, collected, [], ctx)


def _date_from_time_min(time_min: str | None) -> str | None:
    if not time_min:
        return None
    try:
        return datetime.fromisoformat(str(time_min).replace("Z", "+00:00")).date().isoformat()
    except (ValueError, TypeError):
        return None


def _is_week_window(params: dict) -> bool:
    tmin = params.get("time_min")
    tmax = params.get("time_max")
    if not (tmin and tmax):
        return False
    try:
        a = datetime.fromisoformat(str(tmin).replace("Z", "+00:00"))
        b = datetime.fromisoformat(str(tmax).replace("Z", "+00:00"))
        return (b - a).days >= 7
    except (ValueError, TypeError):
        return False
