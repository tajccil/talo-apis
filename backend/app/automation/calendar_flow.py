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
# Informal words / common misspellings that still mean "a calendar entry", so a
# create verb + one of these reads as a create even when the exact noun is off
# ("add the calender", "someone to meet", "set up a sync").
CALENDAR_NOUN_CUES = (
    "calender", "calandar", "meet", "sync", "catch up", "catch-up",
    "1:1", "one on one", "get together", "get-together",
)
CANCEL_WORDS = ("cancel", "delete", "remove", "drop")
UPDATE_WORDS = ("reschedule", "move", "rename", "change", "update", "shift", "postpone")
FREE_WORDS = ("free", "availability", "available", "busy")
# "put … on my calendar" is a create (INC-003); without "put", "on my calendar"
# alone is wrongly classified as a list-events read.
CREATE_WORDS = ("create", "add", "book", "schedule", "set", "new", "arrange", "put")
LIST_WORDS = ("agenda", "upcoming", "schedule", "what do i have", "what's on", "whats on", "show me", "list")

_THAT_ONE = re.compile(
    r"\b(that one|that meeting|that event|the one|this one|it)\b", re.I
)

_REMINDER = re.compile(r"\b(remind me|reminders?|remainders?)\b", re.I)


def is_meet_request(message: str) -> bool:
    """True when the user wants a *Google Meet*, not a plain calendar event.

    Three ways to say it: an explicit phrase ("google meet", "video call"), the
    bare noun ("book a meet"), or "meeting" qualified by the people in it
    ("meeting with bob@example.com"). A plain "schedule a meeting" is not one —
    that stays a calendar event, which needs no attendees.
    """
    low = (message or "").lower()
    if any(k in low for k in MEET_KEYWORDS):
        return True
    # The bare noun ("book a meet", "set up the meet") is a Meet; the *verb*
    # ("someone to meet", "let's meet") is not -- it's a plain calendar event.
    if re.search(r"\b(?:a|an|the|new|another)\s+meet\b", low):
        return True
    return "meet" in low and ("with" in low or "@" in low)


def is_reminder_request(message: str) -> bool:
    return bool(_REMINDER.search(message or ""))


# A calendar entry noun, used by the read-query detector below.
_MEETING_NOUN = r"(?:meeting|meetings|event|events|appointment|appointments|call|calls)"
# Interrogative questions ABOUT existing calendar entries ("who am I meeting
# today?", "with whom do I have a meeting?", "do I have meetings today?", "any
# meetings today?"). These are calendar READS -- they must list events, never be
# hijacked into the meet/create/availability flow by a bare "meeting"/"meet"
# substring. Kept question-shaped and calendar-noun specific so a genuine create
# ("schedule a meeting", "book a call at 3pm") never matches; creates are also
# gated out explicitly by the create/cancel/update-verb guard in the caller.
_CALENDAR_READ_PATTERNS = (
    re.compile(r"\bwho(?:m)?\s+(?:am|do|are|is|'?s|will|have)\b.*\bmeet", re.I),
    re.compile(r"\bwith\s+whom\b", re.I),
    re.compile(r"\bam\s+i\s+meeting\b", re.I),
    re.compile(r"\bdo\s+(?:i|we)\s+have\b.*\b" + _MEETING_NOUN + r"\b", re.I),
    re.compile(r"\bany\s+" + _MEETING_NOUN + r"\b", re.I),
    re.compile(r"\bhow\s+many\s+" + _MEETING_NOUN + r"\b", re.I),
    # Bare "my meetings" / "what about meetings" after a day was established —
    # must list, never create (intent_router's bare "meeting" → create).
    re.compile(r"\b(?:my|the)\s+" + _MEETING_NOUN + r"\b", re.I),
    re.compile(r"\bwhat\s+(?:about|of)\s+(?:my\s+)?" + _MEETING_NOUN + r"\b", re.I),
    re.compile(r"\bwhat\s+do\s+i\s+have\s+on\s+" + _MEETING_NOUN + r"\b", re.I),
    # "today's meetings" / "tomorrow's events" — day-possessive agenda reads.
    re.compile(
        r"\b(?:today'?s|tomorrow'?s|tonight'?s|"
        r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)'?s)\s+"
        + _MEETING_NOUN + r"\b",
        re.I,
    ),
)


def is_calendar_read_query(message: str) -> bool:
    """True for a question asking to READ existing calendar entries ("who am I
    meeting today?", "do I have meetings today?"). Excludes any create/cancel/
    update verb so a real write ("schedule a meeting", "cancel my meeting") is
    never read as a listing."""
    low = (message or "").lower()
    if (any(w in low for w in CREATE_WORDS) or any(w in low for w in CANCEL_WORDS)
            or any(w in low for w in UPDATE_WORDS)):
        return False
    return any(p.search(low) for p in _CALENDAR_READ_PATTERNS)


# A concrete clock time / time-of-day is itself strong evidence of scheduling, so
# a create verb + a time ("add ... from 12 pm") is a create even with no noun.
_TIME_OF_DAY = re.compile(
    r"\b\d{1,2}(?::\d{2})?\s*(?:am|pm)\b"   # 9am, 12 pm, 3:30 pm
    r"|\bat\s+\d{1,2}\b"                    # at 12
    r"|\bnoon\b|\bmidday\b|\bmidnight\b",
    re.I,
)

# A concrete day/date ("tomorrow", "on friday", "next week", "25 jun", "3/4") is
# also strong scheduling evidence, so a create verb + a day is a create even when
# the activity has no calendar noun ("create dinner tomorrow", "book haircut friday").
_DATE_CUE = re.compile(
    r"\b(?:today|tonight|tomorrow|tmrw|tmw|tomorow|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
    r"mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun|"
    r"jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec|"
    r"january|february|march|april|june|july|august|september|october|november|december)\b"
    r"|\bnext\s+\w+|\bthis\s+(?:week|weekend|month|morning|afternoon|evening)\b"
    r"|\bcoming\s+\w+|\bin\s+\d+\s+(?:days?|weeks?)\b|\b\d{1,2}[/-]\d{1,2}\b",
    re.I,
)


def _has_when_cue(low: str) -> bool:
    """True when the message pins a concrete day or time (a clock time, a bare
    hour range like "8 to 9", or a date/day). Used to treat "<create verb>
    <activity> <when>" as an event even without a calendar noun."""
    if _TIME_OF_DAY.search(low) or _DATE_CUE.search(low):
        return True
    return slot_filler.hour_range(low) is not None

# Casual scheduling: an everyday statement of intent to DO an activity
# ("I want to go swimming tomorrow", "I'd like to go to the gym every Thursday").
# There is no create verb or calendar noun, so we recognise the intention itself —
# but only when it is pinned to a time or a repeating schedule, and it isn't
# really another service's job (weather, email, tasks, directions).
_INTENT_LEAD = re.compile(
    r"\b(?:i\s+want\s+to|i\s+wanna|i\s+need\s+to|i\s+would\s+like\s+to|i'?d\s+like\s+to|"
    r"i'?d\s+love\s+to|i\s+plan\s+to|i'?m\s+planning\s+to|i\s+am\s+planning\s+to|"
    r"i'?m\s+thinking\s+of|i\s+am\s+thinking\s+of|i'?m\s+going\s+to|i\s+am\s+going\s+to|"
    r"i\s+intend\s+to|i\s+fancy|i\s+hope\s+to|let'?s|planning\s+to)\b",
    re.I,
)
_OTHER_DOMAIN = re.compile(
    r"\b(?:weather|forecast|temperature|e-?mails?|mails?|inbox|messages?|tasks?|to-?dos?|"
    r"notes?|notebook|onenote|directions?|navigate|route|distance|how\s+far|contacts?|"
    r"headed\s+to|heading\s+to|travell?ing\s+to|on\s+my\s+way\s+to|"
    r"take\s+me\s+to|leave\s+for)\b",
    re.I,
)
_RECURRENCE_CUE = re.compile(
    r"\b(?:every|each|daily|weekly|monthly|fortnight(?:ly)?|annually|"
    r"once\s+a\s+(?:day|week|month|year)|"
    r"mondays|tuesdays|wednesdays|thursdays|fridays|saturdays|sundays)\b",
    re.I,
)
_DATE_CUE = re.compile(
    r"\b(?:tomorrow|today|tonight|this\s+(?:morning|afternoon|evening|week)|next\s+week|"
    r"next\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
    r"morning|afternoon|evening|night)\b",
    re.I,
)


def looks_like_casual_scheduling(message: str) -> bool:
    """True for "I want to <activity> <when/schedule>" style scheduling requests.

    Requires an intention lead-in AND a time or recurrence cue, and excludes
    requests that are really another service's job — so "I want to know the
    weather tomorrow" and "I'd like to see my emails" are not mistaken for events.
    """
    low = (message or "").lower()
    if _OTHER_DOMAIN.search(low):
        return False
    if not _INTENT_LEAD.search(low):
        return False
    return bool(
        _RECURRENCE_CUE.search(low)
        or _DATE_CUE.search(low)
        or _TIME_OF_DAY.search(low)
    )


def classify_calendar_intent(message: str) -> str | None:
    """Return a calendar tool name when the message is clearly calendar-related.

    Reminders are the one exception: they resolve to the ``create_reminder``
    *intent* because they share the ``calendar_create_event`` tool with a plain
    event. ``intent_schemas.resolve`` accepts either name.
    """
    low = (message or "").lower()

    # "delete/complete/update ... task" is the Tasks domain, not calendar. Let the
    # cancel/update branches below skip it so the router's task rules can win.
    # Also workload idioms ("on my table/plate") — never list_events for those.
    task_context = bool(
        re.search(r"\b(?:tasks?|to-?dos?)\b", low)
        or re.search(r"\bon\s+(?:my|the)\s+(?:table|plate)\b", low)
    )

    # "send an email / a mail" (or draft one) is an email action even when it is
    # *about* a meeting ("email Bob about the client sync scheduled for today").
    # The create/meet branches below key off weak calendar cues ("meet", a clock
    # time) and would otherwise hijack such a message -- guard them, mirroring
    # task_context, so the deterministic gmail_send_message rule can win instead.
    email_context = bool(re.search(r"\b(?:e-?mails?|mails?)\b", low)) and bool(
        re.search(r"\b(?:send|sent|sending|draft|drafts?|reply|replied|forward|compose|writ)\w*\b", low)
        or re.match(r"\s*(?:e-?mail|mail)\b", low)
    )

    # "add/include/invite <Name> to [the|that|this|my|our] meeting|event" adds an
    # attendee to an EXISTING event -> update, not a new event. The definite/
    # possessive determiner is the discriminator: "to THAT meeting" references one
    # that already exists, whereas "add A meeting" / "invite Taj to A meeting"
    # (indefinite) is a create. Requires a named person (same trigger
    # attendee_resolution uses) so "add a note to the meeting" doesn't match.
    # Placed before create so the "add" create-verb doesn't win first.
    if (
        not task_context and not email_context
        and re.search(r"\b(?:add|include|invite)\b", low)
        and re.search(r"\bto\s+(?:the|that|this|my|our)\b.*?\b(?:meeting|event|appointment|call)\b", low)
        and (slot_filler.extract_attendee_name_hint(message, []) or slot_filler.find_emails(message))
    ):
        return "calendar_update_event"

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
        # A weekday or a recurrence word is also a concrete change cue, so
        # "move swimming to Wednesday" / "make it every Tuesday" read as updates.
        has_when = has_time or bool(re.search(
            r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
            r"every|each|weekly|daily|monthly|fortnight|weekday|weekend)\b", low))
        if any(n in low for n in CALENDAR_NOUNS) or has_when:
            return "calendar_update_event"

    # After cancel/update so "delete my reminder" still cancels the event.
    if is_reminder_request(low):
        return "create_reminder"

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

    # A question about EXISTING meetings/events ("who am I meeting today?", "with
    # whom do I have a meeting?", "do I have meetings today?") is a READ -> list
    # events. Checked before is_meet_request/create so a bare "meeting"/"meet"
    # substring can't hijack it into the create/availability flow.
    if is_calendar_read_query(message):
        return "calendar_list_events"

    if is_meet_request(low) and not email_context:
        return "meet_create_meeting"

    # "invite <Name>" ("invite Taj", "invite Nidhi tomorrow at 4pm") is itself a
    # create verb -- but bare "invite" is deliberately NOT in CREATE_WORDS below,
    # since "invite"/"invited"/"invitation" also show up as plain NOUNS in mail
    # phrasing ("meeting invites in my inbox", "emails I was invited to"), which
    # must keep routing to Gmail search, not calendar creation. The distinguishing
    # signal is a NAME right after the cue word -- reuse the same precise
    # extractor attendee_resolution's own trigger uses, so both agree on what
    # counts as "this names someone to invite" instead of maintaining two
    # separate heuristics.
    invites_someone = bool(slot_filler.extract_attendee_name_hint(message, []))

    # A create verb decides the intent: "add"/"book"/"schedule" is a write, so as
    # long as there is any scheduling cue (a calendar noun, a meet/sync synonym, a
    # misspelled "calender", or a clock time) build the event -- never read it back.
    create_verb = any(w in low for w in CREATE_WORDS) or invites_someone
    if create_verb and not email_context and not task_context and (
        any(n in low for n in CALENDAR_NOUNS)
        or any(n in low for n in CALENDAR_NOUN_CUES)
        or _TIME_OF_DAY.search(low)
        or invites_someone  # "invite Taj" alone is calendar intent even with no noun/time yet
        # "create dinner tomorrow", "book haircut friday 3pm": a create verb plus
        # a concrete day/time is an event even when the activity names no noun.
        or _has_when_cue(low)
    ):
        return "calendar_create_event"

    # No create verb, but an everyday "I want to <activity> <when>" — schedule it.
    if not email_context and looks_like_casual_scheduling(low):
        return "calendar_create_event"

    # Task noun / plate-table idiom already claimed above as task_context —
    # never steal "what do I have on my plate/table" into list_events.
    if not task_context and (
        any(
            phrase in low
            for phrase in (
                "what do i have", "what do we have",
                "what's on my calendar", "whats on my calendar",
                "on my calendar", "my schedule", "my agenda", "list events",
                "show events", "upcoming events",
                # "anything planned tomorrow?" / "anything scheduled" / "what's
                # planned" — natural ways to ask for the agenda with no explicit
                # calendar noun.
                "anything planned", "anything scheduled",
                "what's planned", "whats planned", "do i have anything planned",
            )
        ) or (any(w in low for w in LIST_WORDS) and "calendar" in low)
    ):
        return "calendar_list_events"

    return None


def calendar_context_from_state(state: dict | None) -> dict:
    if not state:
        return {}
    ctx = state.get("calendar_context")
    return dict(ctx) if isinstance(ctx, dict) else {}


# Tools that read a day/week window (tasks, calendar list, free-busy). Bare
# follow-ups ("what about meetings?") reuse ``lastWindow`` from a prior turn.
_SCHEDULE_WINDOW_TOOLS = frozenset({
    "calendar_list_events", "outlook_calendar_list_events",
    "calendar_find_free_time", "outlook_calendar_find_free_time",
    "tasks_list_tasks", "microsoft_todo_list_tasks",
})


def remember_time_window(
    calendar_context: dict | None, start_date: str | None, range_: str | None = "day",
) -> None:
    """Persist the active day/week so a bare schedule follow-up reuses it.

    ponytail: one key (``lastWindow``), same shape as list-events enrichment.
    """
    if not isinstance(calendar_context, dict):
        return
    iso = (start_date or "").strip()
    if not iso:
        return
    calendar_context["lastWindow"] = {"startDate": iso, "range": range_ or "day"}


def resolve_schedule_date(
    message: str, now: datetime, calendar_context: dict | None = None,
) -> str:
    """ISO day for a schedule read: message cue wins, else ``lastWindow``, else today."""
    iso = slot_filler.resolve_date(message, now)
    if iso:
        return iso
    remembered = ((calendar_context or {}).get("lastWindow") or {}).get("startDate")
    if remembered:
        resolved = slot_filler.resolve_date(str(remembered), now) or str(remembered)[:10]
        if len(resolved) >= 10 and resolved[4] == "-":
            return resolved[:10]
    return (now.date() if now else datetime.now().date()).isoformat()


def apply_schedule_window(
    message: str, collected: dict | None, calendar_context: dict | None, now: datetime,
) -> dict:
    """Fill ``startDate``/``range`` for a schedule read and remember the window.

    Explicit time cues in ``message`` ("today", "Friday", "next week") always
    override a carried ``lastWindow``. No cue → reuse the prior window.
    """
    out = dict(collected or {})
    msg_date = slot_filler.resolve_date(message, now)
    if msg_date:
        out["startDate"] = msg_date
    elif not out.get("startDate"):
        window = (calendar_context or {}).get("lastWindow") or {}
        if window.get("startDate"):
            out["startDate"] = window["startDate"]
        if not out.get("range") and window.get("range"):
            out["range"] = window["range"]
    low = (message or "").lower()
    if not out.get("range") and re.search(
        r"\b(this week|next week|the week|whole week|upcoming|week)\b", low,
    ):
        out["range"] = "week"
    if out.get("startDate"):
        remember_time_window(calendar_context, out["startDate"], out.get("range") or "day")
    return out


def seed_from_calendar_context(collected: dict, calendar_context: dict, tool: str) -> dict:
    """Pre-fill date/title/event_id from conversation memory for cancel/update
    and bare schedule reads (list events/tasks, free-busy).

    Only seeds ``event_id`` when the collected title is empty or a contextual
    pronoun ("it", "that meeting") — never when the user named a different
    event ("delete swimming"), so resolve_event's live search still wins.
    """
    out = dict(collected or {})
    is_resolve = tool in (
        "calendar_cancel_event", "calendar_update_event",
        "outlook_calendar_cancel_event", "outlook_calendar_update_event",
    )
    is_schedule = tool in _SCHEDULE_WINDOW_TOOLS
    if not is_resolve and not is_schedule:
        return out

    window = calendar_context.get("lastWindow") or {}
    if not out.get("startDate") and window.get("startDate"):
        out["startDate"] = window["startDate"]
    if not out.get("range") and window.get("range"):
        out["range"] = window["range"]

    if is_resolve and not out.get("event_id"):
        from app.automation import event_resolution
        ref = event_resolution.single_referenced_event(calendar_context or {})
        title = (out.get("title") or "").strip()
        if ref and event_resolution.references_context(title, title):
            eid = ref.get("id") or ref.get("event_id")
            if eid:
                out["event_id"] = eid
                out["calendar_id"] = (
                    out.get("calendar_id") or ref.get("calendar_id") or "primary"
                )
                if not title and (ref.get("summary") or ref.get("title")):
                    out["title"] = ref.get("summary") or ref.get("title")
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


def _format_event_when(event: dict) -> str:
    """"Monday 2:00 PM" (or "Monday, Jun 5 (all day)") for a disambiguation list."""
    start = event.get("start")
    all_day = isinstance(start, dict) and bool(start.get("date")) and not start.get("dateTime")
    raw = (start.get("dateTime") or start.get("date")) if isinstance(start, dict) else start
    if not raw:
        return "time unknown"
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return str(raw)
    if all_day:
        return f"{dt.strftime('%A, %b')} {dt.day} (all day)"
    hour12 = dt.hour % 12 or 12
    ampm = "AM" if dt.hour < 12 else "PM"
    return f"{dt.strftime('%A')} {hour12}:{dt.minute:02d} {ampm}"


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


def list_events_between(user, provider: str, start: datetime, end: datetime) -> list[dict]:
    """All events between ``start``/``end``, normalized to Google's shape
    (``summary``/``start``/``end``/``location``) regardless of provider.

    Unlike ``search_events_for_resolution``, this is NOT title-filtered — it's
    used by ``conflict_check`` to see everything already on the calendar
    around a requested new event, not to resolve one specific event by name.
    """
    if provider == "microsoft":
        from app.integrations.microsoft import registry as ms_registry
        conn = ms_registry.get_connector("outlook_calendar", user)
        resp = conn.execute_read_action("list_events", {
            "start": start.isoformat(), "end": end.isoformat(),
        })
        return [
            {
                "id": e.get("id"),
                "summary": e.get("title"),
                "start": {"dateTime": e.get("start_time")} if e.get("start_time") else None,
                "end": {"dateTime": e.get("end_time")} if e.get("end_time") else None,
                "location": e.get("location"),
            }
            for e in (resp.get("events") or [])
        ]
    conn = google_registry.get_connector("calendar", user)
    resp = conn.execute_read_action("list_events", {
        "time_min": start.isoformat(), "time_max": end.isoformat(), "max_results": 50,
    })
    return resp.get("events") or []


def recurrence_info(user, provider: str, event_id: str | None, calendar_id: str | None = None) -> dict:
    """Whether an event is part of a recurring series (Google only, for now).

    One live GET on the resolved ``event_id`` — path-independent, so it works
    the same whether the event was resolved from memory, a single match, or a
    tapped selection card (which carries only the id). Best-effort: any failure
    (not connected, transient API error, unknown id) reports "not recurring" so
    a plain delete proceeds rather than erroring.
    """
    if not event_id or provider != "google":
        return {"is_recurring": False, "recurring_event_id": None}
    try:
        conn = google_registry.get_connector("calendar", user)
        resp = conn.execute_read_action(
            "get_event", {"event_id": event_id, "calendar_id": calendar_id or "primary"},
        )
    except Exception:  # noqa: BLE001 — never block a delete on a failed lookup
        return {"is_recurring": False, "recurring_event_id": None}
    recurring_event_id = resp.get("recurring_event_id")
    recurrence = resp.get("recurrence")
    return {
        "is_recurring": bool(recurring_event_id or recurrence),
        "recurring_event_id": recurring_event_id,
    }


def search_events_for_resolution(user, provider: str, collected: dict, now: datetime) -> list[dict]:
    """Public: candidate events for the Event Resolution Engine's search step.

    A thin, provider-aware wrapper over the connector list so the engine in
    :mod:`app.automation.event_resolution` never talks to a connector directly.
    """
    title = (collected.get("title") or "").strip()
    return _list_events_for_resolution(user, provider, collected, now, title)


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
            return None, (
                f'I couldn\'t find any matching meetings for "{title}". '
                "Would you like to create one instead?"
            )
        shown = events[:8]
        options = "\n".join(
            f'{i}. {e.get("summary") or "Untitled"} — {_format_event_when(e)}'
            for i, e in enumerate(shown, start=1)
        )
        return None, (
            f'I found {len(shown)} events matching "{title}":\n{options}\n\n'
            f"Which one would you like to {verb}?"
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


# Which conversation-memory slot a just-executed write updates, so a follow-up
# ("move it", "add John") resolves to the event we just acted on.
_CREATE_TOOLS = (
    "calendar_create_event", "outlook_calendar_create_event",
    "meet_create_meeting", "outlook_calendar_create_meeting",
)
_UPDATE_EXEC_TOOLS = ("calendar_update_event", "outlook_calendar_update_event")
_CANCEL_EXEC_TOOLS = ("calendar_cancel_event", "outlook_calendar_cancel_event")


def _event_from_execute_result(params: dict, result: dict, tool: str = "") -> dict:
    """Reconstruct a memory-shaped event from a write connector's result.

    ``provider`` is derived from the tool name so a later status check
    ("did you invite Jagan?") knows which connector's get_event to call.
    """
    provider = "microsoft" if (tool or "").startswith("outlook_") else "google"
    return {
        "id": result.get("event_id") or params.get("event_id"),
        "summary": result.get("title") or params.get("title"),
        "start": result.get("start") or params.get("start"),
        "end": result.get("end") or params.get("end"),
        "location": params.get("location"),
        "hangout_link": result.get("hangout_link") or result.get("html_link"),
        "calendar_id": params.get("calendar_id") or "primary",
        "provider": provider,
        # The connector + tool that produced this event, so a follow-up update
        # ("add Jagan") routes back to the SAME provider without re-detecting it.
        "connector": "outlook_calendar" if provider == "microsoft" else "calendar",
        "tool": tool or None,
        # The post-write roster, so a follow-up ("remove Rizwan", "who's invited?")
        # resolves against the actual guest list rather than re-fetching.
        "attendees": result.get("attendees") or params.get("attendees"),
    }


def enrich_execute_response(
    tool: str,
    params: dict,
    result: dict | None,
    prior_state: dict | None,
) -> dict | None:
    """Return collect state to preserve after a calendar execute.

    For a **list read** this seeds the disambiguation cache (unchanged). For a
    **write** (create/update/cancel) it records the affected event into
    conversation memory so the very next turn can act on it by reference alone —
    the "Create meeting → Move it to 6 PM" path — carrying forward any memory the
    prior state already held.
    """
    if not result:
        return None
    if tool == "calendar_list_events":
        intent = "list_events"
        collected = {
            "startDate": _date_from_time_min(params.get("time_min")),
            "range": "week" if _is_week_window(params) else "day",
        }
        ctx = build_calendar_context(intent, collected, result)
        return state_with_calendar_context(intent, collected, [], ctx) if ctx else None
    if tool == "outlook_calendar_list_events":
        intent = "list_events_outlook"
        collected = {
            "startDate": _date_from_time_min(params.get("start") or params.get("time_min")),
            "range": "day",
        }
        ctx = build_calendar_context(intent, collected, result)
        return state_with_calendar_context(intent, collected, [], ctx) if ctx else None

    if tool in _CREATE_TOOLS or tool in _UPDATE_EXEC_TOOLS or tool in _CANCEL_EXEC_TOOLS:
        from app.automation import event_resolution
        ctx = calendar_context_from_state(prior_state)
        event = _event_from_execute_result(params, result, tool)
        if not event.get("id"):
            return None
        if tool in _CREATE_TOOLS:
            event_resolution.remember_event(ctx, "last_created_event", event)
        elif tool in _UPDATE_EXEC_TOOLS:
            event_resolution.remember_event(ctx, "last_updated_event", event)
        else:  # cancel/delete: record it, but stop it resolving future mutations
            event_resolution.remember_event(ctx, "last_deleted_event", event)
            event_resolution.forget_event(ctx, event.get("id"))
        # No pending intent — the next message starts fresh, only memory persists.
        return {"calendar_context": ctx}

    return None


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
