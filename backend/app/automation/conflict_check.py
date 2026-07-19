"""Proactive scheduling-conflict detection for calendar create requests.

TALO's job is not to blindly create calendar events -- before a create-event
request is treated as "ready to run", this module looks at what's already on
the calendar around the requested time and, if something looks off (an
overlap, no travel buffer, a likely duplicate, an unusual hour), returns a
friendly prompt with concrete options instead of silently creating the event.

The result is a paused turn: schema-complete but not yet allowed to execute.
See ``collect_service._collect_impl``'s ``_CONFLICT_CHECKED_TOOLS`` branch for
where this plugs in, and ``interpret_reply`` for how the user's answer to the
prompt is turned back into an action on the next turn.

Never raises: any failure to fetch the existing calendar (not connected, a
transient API error) is treated the same as "nothing to flag", so a broken
conflict check can never block scheduling -- it can only make it friendlier.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta

from app.automation import calendar_flow, slot_filler

log = logging.getLogger(__name__)

# --- event priority ---------------------------------------------------------

# (rank, label, keywords) -- lower rank = higher priority; first match wins.
# Unclassified titles ("Sync", "Team meeting") fall through to the default
# below (medium -- a normal work meeting), matching the spec's own examples.
_PRIORITY_TIERS = [
    (0, "highest priority", ("hospital", "doctor", "medical", "emergency", "surgery", "clinic", "dentist")),
    (1, "very high priority", ("interview",)),
    (2, "high priority", ("client",)),
    (4, "low priority", ("coffee", "lunch", "dinner", "breakfast", "gym", "walk", "workout")),
    (5, "flexible", ("birthday", "reminder", "personal")),
]
_DEFAULT_RANK, _DEFAULT_LABEL = 3, "medium priority"


def classify_priority(title: str) -> tuple[int, str]:
    """A coarse importance tier for an event title (lower rank = more important).

    Used only to phrase which of two conflicting events is more worth
    protecting -- never to block anything outright.
    """
    low = (title or "").lower()
    for rank, label, keywords in _PRIORITY_TIERS:
        if any(k in low for k in keywords):
            return rank, label
    return _DEFAULT_RANK, _DEFAULT_LABEL


# --- time parsing ------------------------------------------------------------

def parse_event_dt(node, tzinfo) -> datetime | None:
    """A Google/Outlook event's start/end -- ``{"dateTime": "..."}`` or
    ``{"date": "..."}`` for all-day -- as an aware datetime in ``tzinfo``."""
    if not isinstance(node, dict):
        return None
    raw = node.get("dateTime")
    if raw:
        try:
            dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return None
        return dt.astimezone(tzinfo) if dt.tzinfo else dt.replace(tzinfo=tzinfo)
    raw_date = node.get("date")
    if raw_date:
        try:
            y, m, d = (int(x) for x in str(raw_date).split("-"))
        except (ValueError, TypeError):
            return None
        return datetime(y, m, d, tzinfo=tzinfo)
    return None


def is_all_day(node) -> bool:
    return isinstance(node, dict) and bool(node.get("date")) and not node.get("dateTime")


def fmt_time(dt: datetime) -> str:
    hour12 = dt.hour % 12 or 12
    minute = f":{dt.minute:02d}" if dt.minute else ""
    return f"{hour12}{minute} {'AM' if dt.hour < 12 else 'PM'}"


def _fmt_range(start: datetime, end: datetime) -> str:
    return f"{fmt_time(start)} to {fmt_time(end)}"


def _bulleted(lead: str, options: list[dict]) -> str:
    """Spell the options out as a bulleted list in the message itself (not just
    the structured ``options`` array), so the reply reads naturally in a plain
    chat transcript -- the user can just type back one of the bullets."""
    bullets = "\n".join(f"• {o['label']}" for o in options)
    return f"{lead}\n\nWould you like to:\n{bullets}"


# --- nearest free slot --------------------------------------------------------

def _nearest_free_slot(
    busy: list[tuple[datetime, datetime]], duration: timedelta,
    search_start: datetime, search_end: datetime,
) -> tuple[datetime, datetime] | None:
    """The first gap in ``busy`` (sorted, possibly overlapping) of at least
    ``duration``, within [search_start, search_end]. None if the window is
    packed -- the caller then just omits the "use this slot instead" option."""
    merged: list[list[datetime]] = []
    for b_start, b_end in sorted(busy):
        if merged and b_start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b_end)
        else:
            merged.append([b_start, b_end])

    cursor = search_start
    for b_start, b_end in merged:
        if b_start > cursor and (b_start - cursor) >= duration:
            return cursor, cursor + duration
        if b_end > cursor:
            cursor = b_end
    if search_end - cursor >= duration:
        return cursor, cursor + duration
    return None


def free_gaps(
    busy: list[tuple[datetime, datetime]], window_start: datetime, window_end: datetime,
) -> list[tuple[datetime, datetime]]:
    """Every open gap in ``busy`` (sorted, possibly overlapping) within
    [window_start, window_end] -- the same interval-merge ``_nearest_free_slot``
    uses, generalized to return ALL gaps instead of stopping at the first one
    long enough for a given duration. Used by ``free_time.py`` to present real
    availability ("You're available 8am-3pm and 5pm-11pm") instead of a
    generic "what time?" question."""
    merged: list[list[datetime]] = []
    for b_start, b_end in sorted(busy):
        if merged and b_start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b_end)
        else:
            merged.append([b_start, b_end])

    gaps: list[tuple[datetime, datetime]] = []
    cursor = window_start
    for b_start, b_end in merged:
        if b_start > cursor:
            gaps.append((cursor, min(b_start, window_end)))
        cursor = max(cursor, b_end)
        if cursor >= window_end:
            break
    if cursor < window_end:
        gaps.append((cursor, window_end))
    return [(s, e) for s, e in gaps if e > s]


# --- the check itself ---------------------------------------------------------

_BUFFER_MINUTES = 15
_LATE_NIGHT_HOUR = 23   # 11 PM or later
_EARLY_MORNING_HOUR = 6  # before 6 AM
_TOO_LONG_HOURS = 6
_WORKDAY_START_HOUR = 8
_WORKDAY_END_HOUR = 21


def _normalize_title(title: str) -> str:
    return re.sub(r"\s+", " ", (title or "").strip().lower())


def check(user, provider: str, payload: dict, tzinfo) -> dict | None:
    """Return a conflict prompt (see module docstring), or ``None`` if the
    requested time raises nothing worth flagging.

    ``payload`` is the compiled create-event payload (``title``/``start``/
    ``end``/``location``, naive local ISO strings) -- see
    ``intent_schemas``'s calendar compile step. All-day events (no clock time)
    are skipped: none of these checks are meaningful without one.
    """
    if payload.get("all_day_date") or not (payload.get("start") and payload.get("end")):
        return None
    try:
        new_start = datetime.fromisoformat(str(payload["start"])).replace(tzinfo=tzinfo)
        new_end = datetime.fromisoformat(str(payload["end"])).replace(tzinfo=tzinfo)
    except (ValueError, TypeError):
        return None
    if new_end <= new_start:
        return None  # calendar_time_errors already rejects this; nothing more to add

    title = payload.get("title") or "this event"
    new_rank, _ = classify_priority(title)
    day_start = new_start.replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = day_start + timedelta(days=1)

    try:
        events = calendar_flow.list_events_between(user, provider, day_start, day_end)
    except Exception:  # noqa: BLE001 - a broken conflict check must never block scheduling
        log.exception("conflict_check: failed to list existing events")
        return None

    timed_events = []
    for e in events or []:
        if is_all_day(e.get("start")):
            continue
        e_start = parse_event_dt(e.get("start"), tzinfo)
        e_end = parse_event_dt(e.get("end"), tzinfo)
        if e_start and e_end:
            timed_events.append({**e, "_start": e_start, "_end": e_end})

    # 1) Overlap -- exact or partial. Pick the most significant colliding event.
    overlaps = [e for e in timed_events if e["_start"] < new_end and new_start < e["_end"]]
    if overlaps:
        existing = min(overlaps, key=lambda e: classify_priority(e.get("summary") or "")[0])
        e_rank, _ = classify_priority(existing.get("summary") or "")
        slot = _nearest_free_slot(
            [(e["_start"], e["_end"]) for e in timed_events],
            new_end - new_start,
            max(new_start, day_start.replace(hour=_WORKDAY_START_HOUR)),
            day_start.replace(hour=_WORKDAY_END_HOUR),
        )
        existing_name = existing.get("summary") or "an event"
        lead = (
            f"I noticed you already have {existing_name} from "
            f"{_fmt_range(existing['_start'], existing['_end'])}."
        )
        priority_note = (
            " That looks like the more time-critical one — worth protecting."
            if e_rank < new_rank else ""
        )
        options = [{"id": "proceed", "label": f"Schedule \"{title}\" at the original time anyway"}]
        if slot:
            options.append({
                "id": "use_slot",
                "label": f"Use {_fmt_range(slot[0], slot[1])} instead",
            })
        options.append({"id": "cancel", "label": "Never mind, don't schedule this"})
        return {
            "kind": "overlap",
            "message": _bulleted(lead + priority_note, options),
            "options": options,
            "suggested_start": slot[0].isoformat() if slot else None,
            "suggested_end": slot[1].isoformat() if slot else None,
            "requested_start": new_start.isoformat(),
            "requested_end": new_end.isoformat(),
        }

    # 2) Duplicate -- same title, same day, no time overlap required.
    normalized = _normalize_title(title)
    duplicates = [e for e in timed_events if _normalize_title(e.get("summary") or "") == normalized]
    if duplicates:
        return {
            "kind": "duplicate",
            "message": (
                f"It looks like you already have a similar event (\"{duplicates[0].get('summary')}\") "
                f"scheduled today at {fmt_time(duplicates[0]['_start'])}. Should I create another one anyway?"
            ),
            "options": [
                {"id": "proceed", "label": "Yes, create it anyway"},
                {"id": "cancel", "label": "No, skip it"},
            ],
            "suggested_start": None,
            "suggested_end": None,
            "requested_start": new_start.isoformat(),
            "requested_end": new_end.isoformat(),
        }

    # 3) Back-to-back / no travel buffer -- an existing event ends right where
    # this one starts (or starts right where this one ends), with no gap.
    adjacent = [
        e for e in timed_events
        if timedelta(0) <= (new_start - e["_end"]) < timedelta(minutes=_BUFFER_MINUTES)
        or timedelta(0) <= (e["_start"] - new_end) < timedelta(minutes=_BUFFER_MINUTES)
    ]
    if adjacent:
        other = adjacent[0]
        travel_note = (
            " with a different location"
            if other.get("location") and payload.get("location")
            and _normalize_title(other["location"]) != _normalize_title(payload["location"])
            else ""
        )
        return {
            "kind": "back_to_back",
            "message": (
                f"You may not have enough of a break{travel_note} between \"{other.get('summary') or 'that event'}\" "
                f"and \"{title}\" — they're back-to-back. Would you like me to add a "
                f"{_BUFFER_MINUTES}-minute buffer?"
            ),
            "options": [
                {"id": "add_buffer", "label": f"Add a {_BUFFER_MINUTES}-minute buffer"},
                {"id": "proceed", "label": "Keep it as requested"},
            ],
            "suggested_start": None,
            "suggested_end": None,
            "requested_start": new_start.isoformat(),
            "requested_end": new_end.isoformat(),
        }

    # 4) Unusual hour / day -- confirm intent, never block.
    if new_start.hour >= _LATE_NIGHT_HOUR:
        return _confirm_intent("late_night", f"That's quite late — {fmt_time(new_start)}. Is this intentional?", new_start, new_end)
    if new_start.hour < _EARLY_MORNING_HOUR:
        return _confirm_intent("early_morning", f"I noticed this is very early — {fmt_time(new_start)}. Would you still like me to schedule it?", new_start, new_end)
    if new_start.weekday() >= 5 and new_rank in (2, 3):  # Sat/Sun + client/work-ish
        return _confirm_intent("weekend", "This falls on the weekend. Would you still like to schedule it?", new_start, new_end)

    # 5) Unusually long.
    if (new_end - new_start) >= timedelta(hours=_TOO_LONG_HOURS):
        hours = round((new_end - new_start).total_seconds() / 3600, 1)
        return _confirm_intent("too_long", f"That's {hours} hours — longer than usual. Is that correct?", new_start, new_end)

    return None


def _confirm_intent(kind: str, message: str, new_start: datetime, new_end: datetime) -> dict:
    return {
        "kind": kind,
        "message": message,
        "options": [
            {"id": "proceed", "label": "Yes, schedule it"},
            {"id": "cancel", "label": "No, let's not"},
        ],
        "suggested_start": None,
        "suggested_end": None,
        "requested_start": new_start.isoformat(),
        "requested_end": new_end.isoformat(),
    }


# --- interpreting the user's reply -------------------------------------------

# Multiword PROCEED phrases (matched as substrings against an apostrophe-stripped
# message). Includes the spec's "override the conflict" phrasings — "I will
# manage", "keep both", "ignore conflict" — which all mean "create it anyway".
_PROCEED_WORDS = (
    "anyway", "keep it", "keep the requested", "as requested", "go ahead",
    "yes schedule", "schedule it anyway", "proceed", "that's fine", "thats fine",
    "keep as is", "keep as requested", "sounds good", "yes please", "do it",
    "add it", "i will manage", "ill manage", "i can manage", "keep both",
    "ignore conflict", "ignore the conflict", "override", "thats okay",
    "that is okay", "its fine", "it is fine", "no problem", "no worries",
)
_CANCEL_WORDS = (
    "never mind", "nevermind", "don't schedule", "dont schedule", "cancel this",
    "skip it", "no thanks", "no thank you", "let's not", "lets not", "abandon",
    "leave it", "not now", "dont do", "do not", "forget it",
)

# Bare single-word acknowledgements. Matched by *token membership* (not exact
# whole-string equality) so they resolve even inside a short sentence
# ("ok cancel that", "sure, go for it"). Apostrophes are stripped first, so
# "don't" -> "dont". CANCEL is tested before PROCEED, so an explicit "no"/"stop"
# wins over an incidental proceed word.
_PROCEED_TOKENS = frozenset({
    "yes", "y", "yeah", "yep", "yup", "sure", "ok", "okay", "fine",
    "continue", "proceed", "confirm", "confirmed",
})
_CANCEL_TOKENS = frozenset({"no", "n", "nope", "stop", "cancel", "dont"})

_WORD_RE = re.compile(r"[a-z]+")


def _tokens(text: str) -> set[str]:
    """The set of alphabetic word tokens in ``text`` (already lowercased)."""
    return set(_WORD_RE.findall(text))
_USE_SLOT_WORDS = (
    "use that", "use the slot", "use suggested", "that slot", "sounds good",
    "that works", "use that time", "yes to slot", "the free slot", "that time works",
)
_BUFFER_WORDS = ("add a buffer", "add buffer", "add the buffer", "yes buffer", "add a break")


def shift_by_buffer(start: datetime, end: datetime) -> tuple[datetime, datetime]:
    """Push a requested window later by the standard buffer, keeping duration."""
    delta = timedelta(minutes=_BUFFER_MINUTES)
    return start + delta, end + delta


def fields_for_window(start: datetime, end: datetime) -> dict:
    """The granular ``collected`` fields (startDate/startTime/endTime) for an
    absolute start/end -- how a resolved conflict (a suggested slot, a
    buffered shift) gets folded back into the create-event schema's fields."""
    return {
        "startDate": start.strftime("%Y-%m-%d"),
        "startTime": start.strftime("%H:%M"),
        "endTime": end.strftime("%H:%M"),
    }


def interpret_reply(message: str, pending: dict) -> dict:
    """Map a free-form reply to the conflict prompt onto one action.

    Returns ``{"action": "proceed"|"use_slot"|"add_buffer"|"cancel"|"unclear"}``.
    "unclear" tells the caller this wasn't an answer to the prompt at all (e.g.
    the user just gave a brand-new time) -- treat it as fresh field input
    instead of a menu choice, and let the normal extraction pipeline run.
    """
    low = (message or "").strip().lower()
    if not low:
        return {"action": "unclear"}
    # Strip apostrophes so "don't" -> "dont", "that's okay" -> "thats okay", to
    # match the (apostrophe-free) word lists above uniformly.
    flat = low.replace("'", "").replace("’", "")
    kind = (pending or {}).get("kind")
    if kind == "back_to_back" and any(w in flat for w in _BUFFER_WORDS):
        return {"action": "add_buffer"}
    if pending and pending.get("suggested_start") and any(w in flat for w in _USE_SLOT_WORDS):
        return {"action": "use_slot"}
    # "no problem"/"no worries" are affirmations — don't let their bare "no"
    # token trip the cancel check below.
    flat_for_cancel = flat.replace("no problem", " ").replace("no worries", " ")
    if any(w in flat for w in _CANCEL_WORDS) or (_tokens(flat_for_cancel) & _CANCEL_TOKENS):
        return {"action": "cancel"}
    if any(w in flat for w in _PROCEED_WORDS) or (_tokens(flat) & _PROCEED_TOKENS):
        return {"action": "proceed"}
    # Shared affirmation vocabulary ("go for it", "is correct please go ahead")
    # as a final proceed signal, so every confirm surface understands the same
    # phrasings. Tested AFTER cancel above, so an explicit "no"/"stop" still wins.
    if slot_filler.is_affirmation(message):
        return {"action": "proceed"}
    return {"action": "unclear"}
