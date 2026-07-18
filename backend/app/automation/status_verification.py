"""Answer "did you send it?" / "did you invite Jagan?" / "is it done?" by
RE-CHECKING the live calendar, never by trusting local memory alone.

The user's spec is explicit: a status question must verify the real state
(calendar → invitation → attendees) and return the actual result, not re-run the
creation or parrot what we remember. So we take the event we remembered from the
last create/update, live-refetch it via the connector's ``get_event`` read, and
answer truthfully from what the provider actually holds now.
"""
from __future__ import annotations

import logging
import re

from app.automation import tool_registry

log = logging.getLogger(__name__)

# "did you send/create/add/invite ...", "is it done", "did it go through", ...
_STATUS_RE = re.compile(
    r"\b("
    r"did (you|it) (send|create|add|invite|book|schedule|go|make)|"
    r"did you .*\binvit|"
    r"is it (done|created|added|sent|scheduled|booked|on my calendar)|"
    r"has it been (sent|created|added|scheduled)|"
    r"did (that|the meeting|the event|the invite|it) go through|"
    r"was (it|the invite|the meeting|the event) (sent|created|added)|"
    r"(did|have) you (already )?(sent|send|added|add|created|create)"
    r")\b",
    re.I,
)

_ACK_WORDS = {"you", "it", "that", "the", "a", "an", "meeting", "event", "invite",
              "invitation", "already", "to", "send", "add", "create", "invited"}


def is_status_check(message: str) -> bool:
    return bool(_STATUS_RE.search(message or ""))


def _remembered_event(calendar_context: dict) -> dict | None:
    """The event a status question is about — the most recent create/update we
    recorded. Prefer an update (a later action) over the original create."""
    for slot in ("last_updated_event", "last_created_event"):
        ev = (calendar_context or {}).get(slot)
        if ev and ev.get("id"):
            return ev
    return None


def _person_hint(message: str) -> str | None:
    """A person's name the question asks about ("did you invite JAGAN?"),
    or None for a generic "is it done?"."""
    m = re.search(r"\binvit(?:e|ed|ing)?\s+(?:to\s+)?([A-Za-z][\w.\-]*)", message or "", re.I)
    if m and m.group(1).lower() not in _ACK_WORDS:
        return m.group(1).strip()
    m = re.search(r"\bdid\s+([A-Z][a-z]+)\s+(?:get|receive)\b", message or "")
    if m:
        return m.group(1).strip()
    return None


def _when(start) -> str:
    """A readable time from an event's start (a Google dict or an Outlook/ISO string)."""
    raw = ""
    if isinstance(start, dict):
        raw = start.get("dateTime") or start.get("date") or ""
    elif isinstance(start, str):
        raw = start
    if "T" in raw:
        return raw[11:16]  # HH:MM
    return raw or "the scheduled time"


def _attendee_matches(name: str, attendees: list[dict]) -> dict | None:
    low = name.lower()
    for a in attendees or []:
        email = (a.get("email") or "").lower()
        local = email.split("@", 1)[0]
        if low in email or low in local.replace(".", " ") or local.startswith(low):
            return a
    return None


def verify_last_event(user, calendar_context: dict, message: str) -> str:
    """Live-verify the remembered event and answer truthfully. Never raises."""
    event = _remembered_event(calendar_context)
    if event is None:
        return ("I don't have a recent meeting or event on hand to check. "
                "Tell me which one you mean and I'll verify it.")

    provider = event.get("provider") or "google"
    tool = "outlook_calendar_get_event" if provider == "microsoft" else "calendar_get_event"
    read_params = {"event_id": event["id"], "calendar_id": event.get("calendar_id") or "primary"}

    try:
        live = tool_registry.run_read(user, tool, read_params)
    except Exception as exc:  # noqa: BLE001 — a failed re-check answers honestly, never crashes
        log.info("status_verification: get_event failed (%s)", exc)
        return ("No — I couldn't find that event just now. It may have been cancelled, "
                "or the calendar connection dropped. Would you like me to try again?")

    if not live or not live.get("id") or live.get("status") == "cancelled":
        return ("No — that event no longer exists on your calendar; it looks like it was cancelled.")

    summary = live.get("summary") or event.get("summary") or "your event"
    when = _when(live.get("start") or event.get("start"))
    attendees = live.get("attendees") or []

    hint = _person_hint(message)
    if hint:
        match = _attendee_matches(hint, attendees)
        if match:
            return (f"Yes — “{summary}” is on your calendar at {when}, and {hint} "
                    f"({match['email']}) is on the invite list.")
        return (f"“{summary}” is on your calendar at {when}, but I don't see {hint} "
                f"on the attendee list — the invite may not have gone out.")

    if attendees:
        who = ", ".join(a["email"] for a in attendees[:5] if a.get("email"))
        return (f"Yes — “{summary}” is on your calendar at {when}, "
                f"with {len(attendees)} attendee(s) invited: {who}.")
    return f"Yes — “{summary}” is on your calendar at {when}."
