"""The generic Event Resolution Engine.

Every calendar action that operates on an *existing* event — update, reschedule,
delete, cancel, add/remove attendees, change title/time/location/reminder, add or
remove a Meet link, extend/shorten, duplicate, convert to recurring, and the
recurring variants — resolves the target event through this one module. There is
deliberately no per-action resolution logic anywhere else; a new "operate on an
existing event" action wires itself in by calling :func:`resolve_event` and
handling its three outcomes.

The pipeline is:

1. **Conversation context (STEP 1).** If the current conversation already refers
   to exactly one event (the user just created/updated/selected/viewed it, or a
   prior search left a single result), use it automatically and never ask again.
   This is what powers "move it", "delete it", "add John" with no meeting named.
2. **Search (STEP 2).** Otherwise, take the identifiers the user gave (a title,
   optionally a date) and search the calendar.

The search resolves to exactly one of three outcomes:

* :data:`RESOLVED` — a single event; the caller previews then executes.
* :data:`SELECTION` — several candidates; the caller returns the structured
  ``event_selection`` payload so the frontend can render selectable cards. The
  user taps one, the frontend sends back only its ``event_id``, and resolution
  resumes (the ``event_id`` short-circuits straight to ``RESOLVED``).
* :data:`NONE` — nothing matched; the caller tells the user and may offer to
  search again or create a new event.

Conversation memory (``last_created_event`` … ``last_search_results``) lives in
the ``calendar_context`` dict that the collect flow already threads through the
chat ``state``, so it survives across turns without any new storage.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Literal

# Outcome kinds returned by :func:`resolve_event`.
RESOLVED = "resolved"
SELECTION = "selection"
NONE = "none"

# calendar_context keys that hold a *single* remembered event. Legacy fallback
# order when ``active_event`` is absent: an explicit tap, then the last thing we
# changed, then the last thing we made, then the last thing the user looked at.
# New writes go through :func:`remember_event`, which keeps ``active_event`` as
# the single most-recently-touched event and clears sibling slots that point at
# a different id — so "create Claire → create Q3 → remind me" binds to Q3.
_MEMORY_SLOTS = (
    "last_selected_event",
    "last_updated_event",
    "last_created_event",
    "last_viewed_event",
)
_ACTIVE_EVENT_KEY = "active_event"
_SEARCH_RESULTS_KEY = "last_search_results"

# Positional pick over last_search_results — mirrors email_flow._selected_index
# (kept local to avoid a cross-import cycle).
_ORDINAL_INDEX = {
    "first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2,
    "fourth": 3, "4th": 3, "fifth": 4, "5th": 4,
}
_BARE_ORDINAL_PICK_RE = re.compile(
    r"^\s*(?:the\s+)?"
    r"(?:first|1st|second|2nd|third|3rd|fourth|4th|fifth|5th|"
    r"last|oldest|latest|newest|top|"
    r"(?:number\s+|#\s*)?\d{1,2}(?:st|nd|rd|th)?)"
    r"(?:\s+one)?\s*[.!?]*\s*$",
    re.I,
)

# A purely contextual reference — "it", "that meeting", "this one", "my previous
# event", "the calendar we created" — carries no identifier of its own, so it
# must be resolved from conversation memory. Every alternative is anchored to a
# referential DETERMINER (that/this/the/previous/last/…​ or "we/I created"); a
# bare object noun is deliberately excluded so "create a calendar event" is a
# fresh create, never a pointer at a prior event.
_EVENT_NOUN = r"(?:calendar\s+)?(?:event|meeting|appointment|call|calendar)"
_CONTEXTUAL_REF = re.compile(
    r"\b("
    r"that one|that meeting|that event|this meeting|this event|"
    r"the one|the meeting|the event|this one|it|"
    # "my previous event", "the last meeting", "that prior appointment"
    rf"(?:previous|last|prior|earlier|recent|latest)\s+{_EVENT_NOUN}|"
    # "the event we created", "the calendar we set up", "the one I scheduled"
    rf"(?:the\s+)?(?:{_EVENT_NOUN}|one)\s+(?:we|i)\s+(?:just\s+)?"
    r"(?:created|made|set\s*up|setup|scheduled|added|booked|planned)"
    r")\b",
    re.I,
)

# Human labels for the action, used in the selection prompt ("… you want to
# delete."). Anything not listed falls back to a generic "update".
_ACTION_VERB = {
    "cancel": "cancel",
    "delete": "delete",
    "remove": "remove",
    "update": "update",
    "reschedule": "reschedule",
    "add_attendees": "update",
    "remove_attendees": "update",
    "duplicate": "duplicate",
    "set_location": "set the location on",
}


# --- conversation memory ---------------------------------------------------

def _slim_event(event: dict | None) -> dict | None:
    """A compact, storable snapshot of an event for conversation memory.

    Keeps only what resolution and the preview need, so the chat ``state`` that
    round-trips to the client stays small and free of provider cruft.
    """
    if not event:
        return None
    eid = event.get("event_id") or event.get("id")
    if not eid:
        return None
    return {
        "id": eid,
        "summary": event.get("summary") or event.get("title"),
        "start": event.get("start") or event.get("start_time"),
        "end": event.get("end") or event.get("end_time"),
        "location": event.get("location"),
        "hangout_link": event.get("hangout_link") or event.get("html_link"),
        "calendar_id": event.get("calendar_id") or "primary",
        "provider": event.get("provider"),
        # The connector + tool that produced it, so a follow-up update routes
        # back to the same provider. Omitted when absent to stay compact.
        **({"connector": event["connector"]} if event.get("connector") else {}),
        **({"tool": event["tool"]} if event.get("tool") else {}),
        # The guest list, when known, so a follow-up ("remove Rizwan", "who's
        # on it?") resolves against the remembered roster. Omitted when absent
        # so a read/list memory that never carried attendees stays compact.
        **({"attendees": event["attendees"]} if event.get("attendees") else {}),
    }


def remember_event(calendar_context: dict, slot: str, event: dict | None) -> dict:
    """Record ``event`` in a single-event memory slot (e.g. ``last_created_event``).

    When ``slot`` is a resolution slot, also promotes the event to
    ``active_event`` and drops sibling resolution slots that still point at a
    *different* event — otherwise an older ``last_selected_event`` /
    ``last_updated_event`` would keep winning over a newer create.

    Returns the (mutated) context so callers can chain. A ``None``/id-less event
    is ignored rather than clobbering a good memory with an empty one.
    """
    slim = _slim_event(event)
    if slim is not None:
        calendar_context[slot] = slim
        if slot in _MEMORY_SLOTS:
            calendar_context[_ACTIVE_EVENT_KEY] = slim
            eid = slim.get("id") or slim.get("event_id")
            for other in _MEMORY_SLOTS:
                if other == slot:
                    continue
                prev = calendar_context.get(other)
                if not isinstance(prev, dict):
                    continue
                pid = prev.get("id") or prev.get("event_id")
                if pid and pid != eid:
                    calendar_context.pop(other, None)
    return calendar_context


def remember_search_results(calendar_context: dict, events: list[dict] | None) -> dict:
    """Record the candidates from the last search so a later reference resolves.

    A single result is itself an unambiguous reference for the next turn.
    """
    slims = [s for s in (_slim_event(e) for e in (events or [])) if s]
    calendar_context[_SEARCH_RESULTS_KEY] = slims
    return calendar_context


def forget_event(calendar_context: dict, event_id: str | None) -> dict:
    """Drop a now-gone event from every *resolvable* memory slot.

    Called after a delete/cancel so a later "move it" can't resolve to an event
    that no longer exists. The ``last_deleted_event`` record is left in place (it
    is not a resolution slot) so the turn can still refer to what was removed.
    """
    if not event_id:
        return calendar_context
    for slot in _MEMORY_SLOTS:
        ev = calendar_context.get(slot)
        if isinstance(ev, dict) and (ev.get("id") or ev.get("event_id")) == event_id:
            calendar_context.pop(slot, None)
    active = calendar_context.get(_ACTIVE_EVENT_KEY)
    if isinstance(active, dict) and (active.get("id") or active.get("event_id")) == event_id:
        calendar_context.pop(_ACTIVE_EVENT_KEY, None)
    results = calendar_context.get(_SEARCH_RESULTS_KEY)
    if isinstance(results, list):
        calendar_context[_SEARCH_RESULTS_KEY] = [
            e for e in results if (e.get("id") or e.get("event_id")) != event_id
        ]
    return calendar_context


def single_referenced_event(calendar_context: dict) -> dict | None:
    """The one event the conversation currently refers to, or ``None``.

    Prefers ``active_event`` (most recently touched). Falls back to single-event
    slots in trust order, then a search that left exactly one result. Returns
    ``None`` when nothing — or more than one thing — is referenced, so the
    caller knows it must search/disambiguate.
    """
    context = calendar_context or {}
    active = context.get(_ACTIVE_EVENT_KEY)
    if isinstance(active, dict) and (active.get("id") or active.get("event_id")):
        return active
    # Stale multi-slot memory (pre-active_event): if slots disagree on which
    # event is current, do not guess — force search/clarify.
    distinct = []
    seen: set = set()
    for slot in _MEMORY_SLOTS:
        event = context.get(slot)
        if not isinstance(event, dict):
            continue
        eid = event.get("id") or event.get("event_id")
        if eid and eid not in seen:
            seen.add(eid)
            distinct.append(event)
    if len(distinct) == 1:
        return distinct[0]
    if len(distinct) > 1:
        return None
    results = context.get(_SEARCH_RESULTS_KEY)
    if isinstance(results, list) and len(results) == 1:
        return results[0]
    # Backwards-compatible fallback: the older list-read cache.
    legacy = context.get("lastEvents")
    if isinstance(legacy, list) and len(legacy) == 1:
        return legacy[0]
    return None


def _ordinal_index(low: str, count: int) -> int | None:
    """0-based index from 'the second one' / '2nd' / 'last', or None."""
    if count <= 0:
        return None
    if re.search(r"\b(last|oldest|earliest|bottom)\b", low):
        return count - 1
    if re.search(r"\b(latest|newest|first|most recent|top)\b", low):
        return 0
    for word, idx in _ORDINAL_INDEX.items():
        if re.search(rf"\b{re.escape(word)}\b", low):
            return idx if idx < count else None
    m = re.search(r"\b(?:number\s+|#\s*)?(\d{1,2})(?:st|nd|rd|th)?\b", low)
    if m:
        idx = int(m.group(1)) - 1
        if 0 <= idx < count:
            return idx
    return None


def select_ordinal_from_search(message: str, calendar_context: dict | None) -> dict | None:
    """Pick one event from ``last_search_results`` by ordinal ("the second one").

    Remembers it as ``last_selected_event`` when found. Returns the event or
    ``None`` when there is no list / no ordinal / out of range.
    """
    ctx = calendar_context if isinstance(calendar_context, dict) else {}
    results = ctx.get(_SEARCH_RESULTS_KEY)
    if not isinstance(results, list) or len(results) < 1:
        legacy = ctx.get("lastEvents")
        results = legacy if isinstance(legacy, list) else []
    if not results:
        return None
    low = (message or "").lower().strip()
    idx = _ordinal_index(low, len(results))
    if idx is None:
        return None
    picked = results[idx]
    if not isinstance(picked, dict):
        return None
    remember_event(ctx, "last_selected_event", picked)
    return picked


def is_bare_ordinal_pick(message: str) -> bool:
    """True when the whole message is only an ordinal pick ("the second one")."""
    return bool(_BARE_ORDINAL_PICK_RE.match((message or "").strip()))


def references_context(message: str, title: str | None) -> bool:
    """True when the user is pointing at an event by context, not by name.

    An empty identifier ("move it to 6") or an explicit pronoun ("delete that
    meeting") both mean "the event we're already talking about".
    """
    if not (title or "").strip():
        return True
    return bool(_CONTEXTUAL_REF.fullmatch((title or "").strip()) or _CONTEXTUAL_REF.search(message or ""))


# --- rich cards + structured selection -------------------------------------

def _fmt_person(person) -> str | None:
    if isinstance(person, dict):
        return person.get("displayName") or person.get("name") or person.get("email")
    if isinstance(person, str):
        return person
    return None


def _attendee_names(event: dict) -> list[str]:
    names = []
    for a in event.get("attendees") or []:
        name = _fmt_person(a)
        if name:
            names.append(name)
    return names


def _when_parts(event: dict) -> tuple[str, str]:
    """(date_label, time_label) for a card, e.g. ("Mon, Jul 6", "2:00 PM - 3:00 PM")."""
    start = event.get("start") or event.get("start_time")
    end = event.get("end") or event.get("end_time")
    start_dt, all_day = _parse_when(start)
    end_dt, _ = _parse_when(end)
    if start_dt is None:
        return "Date unknown", "Time unknown"
    date_label = start_dt.strftime("%a, %b ") + str(start_dt.day)
    if all_day:
        return date_label, "All day"
    time_label = _clock(start_dt)
    if end_dt is not None:
        time_label = f"{time_label} - {_clock(end_dt)}"
    return date_label, time_label


def _parse_when(value) -> tuple[datetime | None, bool]:
    all_day = isinstance(value, dict) and bool(value.get("date")) and not value.get("dateTime")
    raw = (value.get("dateTime") or value.get("date")) if isinstance(value, dict) else value
    if not raw:
        return None, all_day
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")), all_day
    except (ValueError, TypeError):
        return None, all_day


def _clock(dt: datetime) -> str:
    hour12 = dt.hour % 12 or 12
    ampm = "AM" if dt.hour < 12 else "PM"
    return f"{hour12}:{dt.minute:02d} {ampm}"


def event_card(event: dict) -> dict:
    """A selectable card for one candidate event (see FRONTEND REQUIREMENTS)."""
    date_label, time_label = _when_parts(event)
    return {
        "event_id": event.get("event_id") or event.get("id"),
        "title": event.get("summary") or event.get("title") or "Untitled",
        "date": date_label,
        "time": time_label,
        "organizer": _fmt_person(event.get("organizer")),
        "attendees": _attendee_names(event),
        "location": event.get("location"),
        "meeting_link": event.get("hangout_link") or event.get("html_link"),
    }


def build_event_selection(action: str, events: list[dict]) -> dict:
    """The structured ``event_selection`` payload the frontend renders as cards."""
    verb = _ACTION_VERB.get(action, "update")
    return {
        "type": "event_selection",
        "action": action,
        "message": f"I found a few that match — which one would you like me to {verb}?",
        "events": [event_card(e) for e in events],
    }


# --- the engine ------------------------------------------------------------

def _resolved(event: dict, calendar_id: str | None = None) -> dict:
    return {
        "status": RESOLVED,
        "event": {
            "event_id": event.get("event_id") or event.get("id"),
            "calendar_id": calendar_id or event.get("calendar_id") or "primary",
            "title": event.get("summary") or event.get("title"),
        },
    }


def resolve_event(
    user,
    *,
    action: str,
    collected: dict,
    now: datetime,
    calendar_context: dict | None = None,
    provider: Literal["google", "microsoft"] = "google",
    message: str = "",
    search_events=None,
) -> dict:
    """Resolve which existing event an action targets. The single entry point.

    ``action`` is a coarse verb ("cancel", "delete", "update", "reschedule",
    "add_attendees", …) used only to phrase the selection prompt. ``search_events``
    is an injectable ``(user, collected, now) -> list[event]`` used when a search
    is needed (defaults to the shared calendar search); tests pass a fake.

    Returns a dict whose ``status`` is one of :data:`RESOLVED`, :data:`SELECTION`,
    or :data:`NONE`. Never raises for "not found" — that is the ``NONE`` outcome.
    """
    collected = collected or {}
    # NB: preserve the caller's dict identity (do not `or {}`) — an *empty* context
    # is the common first-turn case, and the engine writes conversation memory
    # into this dict in place for the caller to persist in the chat state.
    if calendar_context is None:
        calendar_context = {}

    # 0. Already resolved: the frontend tapped a card and sent back its event_id,
    #    or an id was carried in. Short-circuit — never search or re-ask.
    if collected.get("event_id"):
        remember_event(calendar_context, "last_selected_event", {
            "id": collected["event_id"],
            "summary": collected.get("title"),
            "calendar_id": collected.get("calendar_id"),
        })
        return _resolved(collected, collected.get("calendar_id"))

    title = (collected.get("title") or "").strip()

    # 1. STEP 1 — conversation context. A purely contextual reference ("it",
    #    "that meeting", or no name at all) resolves from memory when exactly one
    #    event is referenced. Never ask again. This is ONLY for pronoun/empty
    #    references — a NAMED target ("delete swimming") deliberately does NOT
    #    short-circuit to memory here; it goes to the live search below, so a
    #    stale/duplicate remembered event can never be acted on without first
    #    consulting the real calendar (spec priority: live > pending > memory).
    if references_context(message, title):
        remembered = single_referenced_event(calendar_context)
        if remembered is not None:
            remember_event(calendar_context, "last_selected_event", remembered)
            return _resolved(remembered)

    # 1b. Active-event shortcut for a NAMED delete/update: when the conversation
    #     already has one event and the user's title clearly refers to it
    #     ("delete the lunch plan" while last_created is "Client Lunch"), use
    #     that event_id — do not open a fresh title search. A title that does
    #     NOT match the active event still falls through to live search.
    remembered = single_referenced_event(calendar_context)
    if remembered is not None and title and _title_refers_to_event(title, remembered):
        remember_event(calendar_context, "last_selected_event", remembered)
        return _resolved(remembered)

    # 2. STEP 2 — search the LIVE calendar for the identifiers the user gave.
    if search_events is None:
        from app.automation import calendar_flow
        search_events = lambda u, c, n: calendar_flow.search_events_for_resolution(
            u, provider, c, n,
        )
    events = search_events(user, collected, now) or []
    remember_search_results(calendar_context, events)

    matches = _rank_matches(events, title)
    # The connector's ``q`` is full-text (matches description/location/attendees,
    # not just the summary), and the local extractor can leave verb noise in the
    # title ("Move testing talo"). A lone survivor is taken as the intended event
    # ONLY when it shares a word with the requested title — so an unrelated
    # full-text hit is never silently deleted/updated (it falls to SELECTION).
    if not matches and len(events) == 1 and _shares_word(title, events[0]):
        matches = list(events)

    # The remembered event acts only as a tie-breaker/fallback AFTER the live
    # search, never before it.
    remembered = single_referenced_event(calendar_context) if title else None

    if len(matches) == 1:
        remember_event(calendar_context, "last_selected_event", matches[0])
        return _resolved(matches[0])

    if len(matches) > 1:
        # Several live matches: if one of them is the event we just touched,
        # prefer it (the user most likely means the same one) instead of asking.
        if remembered is not None:
            rid = remembered.get("id") or remembered.get("event_id")
            for m in matches:
                if (m.get("id") or m.get("event_id")) == rid:
                    remember_event(calendar_context, "last_selected_event", m)
                    return _resolved(m)
        return {"status": SELECTION, "selection": build_event_selection(action, matches)}

    if not events:
        # Live calendar returned nothing (e.g. the event is outside the search
        # window). Fall back to a remembered event whose title matches — last
        # resort, so a named reference the user clearly meant still resolves.
        if remembered is not None:
            summary = (remembered.get("summary") or "").strip().lower()
            if summary and title.lower() in (summary, *summary.split(" — ")):
                remember_event(calendar_context, "last_selected_event", remembered)
                return _resolved(remembered)
        return {"status": NONE, "message": _no_match_message(title)}
    # Nothing matched the title, but the calendar has events — let the user pick.
    return {"status": SELECTION, "selection": build_event_selection(action, events[:8])}


# Curated activity synonyms — the third ranking tier. Only consulted when exact
# and substring matching both fail, so it never overrides a real title hit. Kept
# tight and symmetric; deliberately NOT including cross-category pairs (e.g.
# "meeting"/"dinner") that would make "delete dinner" match a "Meeting".
_SYNONYM_GROUPS = [
    {"gym", "workout", "exercise", "fitness", "training"},
    {"dinner", "supper"},
    {"lunch", "luncheon"},
    {"standup", "stand-up", "scrum", "daily"},
    {"doctor", "physician", "clinic", "appointment"},
    {"call", "phone call"},
    {"walk", "stroll"},
]
_SYNONYMS: dict[str, set[str]] = {}
for _g in _SYNONYM_GROUPS:
    for _w in _g:
        _SYNONYMS.setdefault(_w, set()).update(_g - {_w})


def _summary_of(event: dict) -> str:
    return (event.get("summary") or event.get("title") or "").lower()


# Determiners / generic nouns stripped when comparing a named delete/update
# target ("the lunch plan") against the active event ("Client Lunch").
_TITLE_NOISE = frozenset({
    "the", "a", "an", "my", "our", "this", "that",
    "plan", "event", "meeting", "appointment", "call", "calendar", "one",
})


def _title_refers_to_event(title: str, event: dict) -> bool:
    """True when a named target clearly means the active conversation event.

    Used so "delete the lunch plan" while ``last_created_event`` is "Client Lunch"
    resolves by event_id instead of opening a fresh title search.
    """
    summary = _summary_of(event)
    low = (title or "").strip().lower()
    if not summary or not low:
        return False
    if low == summary or low in summary or summary in low:
        return True
    title_words = {w for w in re.findall(r"[a-z]+", low) if w not in _TITLE_NOISE}
    summary_words = set(re.findall(r"[a-z]+", summary))
    if title_words and (title_words <= summary_words or title_words & summary_words):
        return True
    aliases = _synonyms_for(low)
    return bool(aliases and any(a in summary for a in aliases))


def _shares_word(title: str, event: dict) -> bool:
    """True when the title is empty or shares any alphabetic word with the
    event's summary — the guard that keeps a lone full-text search hit from
    being acted on when it has nothing to do with what the user named."""
    title = (title or "").strip().lower()
    if not title:
        return True
    words = set(re.findall(r"[a-z]+", title))
    summary_words = set(re.findall(r"[a-z]+", _summary_of(event)))
    return bool(words & summary_words)


def _synonyms_for(title: str) -> set[str]:
    """Synonym words for any token in ``title`` (e.g. 'workout' -> {'gym', ...})."""
    out: set[str] = set()
    for word in re.findall(r"[a-z]+", title.lower()):
        out.update(_SYNONYMS.get(word, set()))
    return out


def _rank_matches(events: list[dict], title: str) -> list[dict]:
    """Events matching ``title``, ranked: exact title, then substring, then
    synonym; all events when untitled."""
    if not events:
        return []
    if not title:
        return list(events[:8])
    low = title.lower()
    exact = [e for e in events if _summary_of(e) == low]
    if exact:
        return exact
    partial = [e for e in events if low in _summary_of(e)]
    if partial:
        return partial
    aliases = _synonyms_for(low)
    if aliases:
        return [e for e in events if any(a in _summary_of(e) for a in aliases)]
    return []


def _no_match_message(title: str) -> str:
    if title:
        return (
            f'Hmm, I couldn\'t find any event matching "{title}". '
            "Shall I have another look, or would you like me to pop a new one in instead?"
        )
    return (
        "Hmm, I couldn't find any event matching that. "
        "Shall I have another look, or would you like me to pop a new one in instead?"
    )
