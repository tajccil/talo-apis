"""Session stages for meeting / calendar-event creation.

Thin FSM layered on the existing schema + pending-attendee overlays — not a
new orchestrator. Stages mirror what ``intent_schemas._CalendarSchema`` and
``pending_attendee_*`` already imply, so resume / collect can classify replies
by active stage instead of treating every turn as a fresh tool dispatch.

    IDLE → WAIT_TIME → WAIT_INVITE → WAIT_CONTACT_SELECTION → CREATE_EVENT → DONE
"""
from __future__ import annotations

import re

STAGE_IDLE = "IDLE"
STAGE_WAIT_TIME = "WAIT_TIME"
STAGE_WAIT_INVITE = "WAIT_INVITE"
STAGE_WAIT_CONTACT_SELECTION = "WAIT_CONTACT_SELECTION"
STAGE_CREATE_EVENT = "CREATE_EVENT"
STAGE_DONE = "DONE"

STAGE_KEY = "meeting_stage"

# Fields that must survive mid-workflow replies ("yes", "7", "no", "skip").
PROTECTED_FIELDS = (
    "title", "startDate", "startTime", "endTime", "duration", "endDate",
    "attendees", "allDay",
)

_MEETING_CREATE_TOOLS = frozenset({
    "calendar_create_event", "meet_create_meeting",
    "outlook_calendar_create_event", "outlook_calendar_create_meeting",
})

_SKIP_INVITE_RE = re.compile(
    r"^\s*(?:"
    r"no|nope|nah|none|skip(?:\s+it)?|"
    r"don'?t\s+invite(?:\s+anyone)?|"
    r"do\s+not\s+invite|"
    r"skip\s+attendees?|"
    r"no\s+attendees?|"
    r"without\s+(?:attendees?|guests?|invitees?)|"
    r"just\s+(?:me|myself)|only\s+me|"
    r"no\s+one|nobody|no\s+guests?"
    r")\s*[.!,]*\s*$",
    re.I,
)


def is_meeting_create_tool(tool: str | None) -> bool:
    return (tool or "") in _MEETING_CREATE_TOOLS


def is_skip_invite(message: str) -> bool:
    """True when the user declines inviting anyone (WAIT_INVITE)."""
    return bool(_SKIP_INVITE_RE.match((message or "").strip()))


def derive_stage(schema, collected: dict | None, calendar_context: dict | None) -> str:
    """Compute the active stage from schema + collected + pending overlays."""
    collected = collected or {}
    ctx = calendar_context or {}
    tool = getattr(schema, "tool", None) if schema is not None else None
    if not is_meeting_create_tool(tool):
        return STAGE_IDLE

    if ctx.get("pending_attendee_confirm") or ctx.get("pending_attendee_email"):
        return STAGE_WAIT_CONTACT_SELECTION

    title_ok = bool(str(collected.get("title") or "").strip())
    date_ok = bool(str(collected.get("startDate") or "").strip())
    time_ok = bool(collected.get("allDay")) or bool(str(collected.get("startTime") or "").strip())
    end_ok = (
        bool(collected.get("allDay"))
        or bool(str(collected.get("endTime") or "").strip())
        or bool(str(collected.get("duration") or "").strip())
    )
    if not title_ok or not date_ok or not time_ok or not end_ok:
        return STAGE_WAIT_TIME

    wants_attendees = bool(getattr(schema, "_wants_attendees", lambda: False)())
    if wants_attendees and not collected.get("attendees_skipped"):
        if not (collected.get("attendees") or []):
            return STAGE_WAIT_INVITE
        if not collected.get("attendees_done"):
            return STAGE_WAIT_INVITE

    # Ready to compile / write (or conflict confirm still pending).
    if ctx.get("pending_conflict"):
        return STAGE_CREATE_EVENT
    return STAGE_CREATE_EVENT


def sync_stage(calendar_context: dict, schema, collected: dict | None) -> str:
    """Write derived stage onto ``calendar_context``; return it."""
    stage = derive_stage(schema, collected, calendar_context)
    calendar_context[STAGE_KEY] = stage
    return stage


def clear_session(calendar_context: dict) -> None:
    """Terminate the meeting workflow and drop invite micro-turn state."""
    if not isinstance(calendar_context, dict):
        return
    calendar_context[STAGE_KEY] = STAGE_DONE
    for key in (
        "pending_attendee_confirm", "pending_attendee_email",
        "_attendee_name_queue", "_pending_attendee_hint",
    ):
        calendar_context.pop(key, None)


def protect_updates(
    collected: dict,
    updates: dict,
    *,
    message: str,
    stage: str | None,
) -> dict:
    """Drop update keys that would overwrite established entities with noise.

    Confirm / decline / ordinal replies must never replace title, time, or the
    attendee list already collected.
    """
    if not updates:
        return {}
    if stage in (None, STAGE_IDLE, STAGE_DONE):
        return dict(updates)

    from app.automation import slot_filler

    text = (message or "").strip()
    low = text.lower()
    noise = (
        slot_filler.is_affirmation(text)
        or slot_filler.is_decline(text)
        or is_skip_invite(text)
        or text.isdigit()
        or bool(re.match(r"^\s*\d{1,2}\s*[.)]?\s*$", text))
        or bool(re.search(r"\b(?:take|pick|choose|select)\s+the\s+\d", low))
        or bool(re.search(
            r"\b(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|"
            r"1st|2nd|3rd|4th|5th|6th|7th|8th|9th|10th)\b",
            low,
        ))
    )
    out = {}
    for k, v in updates.items():
        if v in (None, "", [], {}):
            continue
        if noise and k in PROTECTED_FIELDS and collected.get(k) not in (None, "", [], {}):
            continue
        out[k] = v
    return out
