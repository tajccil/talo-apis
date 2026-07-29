"""Intent schemas: the required-fields contract for each automation.

Every automation the collect flow understands is described here as an
``IntentSchema``: a canonical intent name, the tool/function it ultimately
calls, the granular fields it collects from the user (e.g. ``startDate`` /
``startTime`` rather than a single opaque ``start``), the requirements that
decide when it is complete, and a ``compile`` step that turns the collected
fields into the concrete tool payload (e.g. ``start``/``end`` ISO datetimes).

Keeping the *collected* fields granular is what lets the flow ask only for what
is genuinely missing — if we already know the date, we never ask for it again,
we only ask for the end time or duration.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone as _timezone
from typing import Callable

from app.automation import slot_filler


@dataclass(frozen=True)
class Field:
    name: str
    question: str
    input_type: str = "text"
    placeholder: str = ""
    suggestions: tuple = ()


@dataclass(frozen=True)
class Requirement:
    """One thing the user must supply. Satisfied if ANY of ``fields`` is set.

    A multi-field requirement models "one of these" (end time *or* duration).
    """
    key: str
    fields: tuple
    question: str
    input_type: str = "text"
    placeholder: str = ""
    suggestions: tuple = ()


@dataclass(frozen=True)
class ValidationRule:
    """One reusable, named check over already-collected fields.

    Distinct from ``Requirement``: a requirement is about a field being
    *missing*, a rule is about a present value being *malformed* (e.g. a
    recurrence end-date and an occurrence count both set). ``check`` returns
    a user-facing error message, or ``None`` if the value passes.
    """
    key: str
    check: Callable[[dict], str | None]


# No canned title chips in chat — users type the name (placeholders stay for docs).
_EVENT_TITLES: tuple = ()
_REMINDER_TITLES: tuple = ()


def _is_blank(value) -> bool:
    return value is None or value == "" or value == [] or value == {}


@dataclass
class IntentSchema:
    intent: str
    tool: str
    mode: str  # "read" | "write"
    fields: list[Field]
    requirements: list[Requirement]
    extractor: str = "generic"  # "calendar" | "generic"
    validators: list[ValidationRule] = field(default_factory=list)

    # --- introspection ---
    def field(self, name: str) -> Field | None:
        return next((f for f in self.fields if f.name == name), None)

    def public_fields(self) -> list[dict]:
        return [
            {"name": f.name, "question": f.question, "input_type": f.input_type,
             "placeholder": f.placeholder, "suggestions": list(f.suggestions)}
            for f in self.fields
        ]

    def missing_requirements(self, collected: dict) -> list[Requirement]:
        collected = collected or {}
        return [r for r in self.requirements
                if all(_is_blank(collected.get(name)) for name in r.fields)]

    def is_complete(self, collected: dict) -> bool:
        return not self.missing_requirements(collected)

    def validation_errors(self, collected: dict) -> list[str]:
        """Malformed-value checks, run only once every requirement is met."""
        collected = collected or {}
        errors = []
        for rule in self.validators:
            msg = rule.check(collected)
            if msg:
                errors.append(msg)
        return errors

    # --- questions ---
    def questions_for(self, collected: dict) -> list[dict]:
        """Ask only for the still-missing requirements (overridable per intent)."""
        return [self._question(r) for r in self.missing_requirements(collected)]

    def _question(self, r: Requirement) -> dict:
        return {
            "field": r.key,
            "fields": list(r.fields),
            "question": r.question,
            "input_type": r.input_type,
            "placeholder": r.placeholder,
            "suggestions": list(r.suggestions),
        }

    # --- compile to tool payload ---
    def compile(self, collected: dict, now: datetime, timezone: str | None = None) -> dict:
        """Default: pass through known field names verbatim."""
        names = {f.name for f in self.fields}
        return {k: v for k, v in (collected or {}).items() if k in names and not _is_blank(v)}


class _CalendarSchema(IntentSchema):
    """Calendar/Meet: granular date+time collection, end-from-duration, no re-asking the date.

    A Meet also needs people. It asks for one invitee (a Meet with nobody in it
    is not a meeting), then offers one optional round per extra person: the
    round closes as soon as a reply carries no new address — "no", "that's all",
    or anything else without an @ in it. ``attendees_done`` records that close.

    Sync / catch-up / 1:1 style calendar creates (title cue) also ask **who**
    before when — incomplete-suite INC-001 expects "Schedule a sync" to clarify
    attendees first, not day/duration.
    """

    # Titles that imply a people meeting even on plain calendar_create_event.
    # Deliberately excludes "standup" (often solo / team block with no invitees).
    # Matching is via collected["_people_meeting"] from the extractor — not a
    # substring of an arbitrary title ("Project Sync" must not force attendees).
    _PEOPLE_TITLE_RE = re.compile(
        r"^(sync|catch[- ]?up|1:1|one[- ]on[- ]one|one-on-one)$", re.I,
    )

    def _wants_attendees(self) -> bool:
        return self.intent == "create_meeting"

    def _people_meeting_pending(self, collected: dict) -> bool:
        """True when we still need a first invitee for a people-shaped create."""
        if collected.get("attendees_skipped"):
            return False
        if not _is_blank(collected.get("attendees")):
            return False
        if self._wants_attendees():
            return True
        if collected.get("_people_meeting"):
            return True
        title = (collected.get("title") or "").strip()
        return bool(title and self._PEOPLE_TITLE_RE.match(title))

    def _needs_first_attendee(self, collected: dict) -> bool:
        return self._people_meeting_pending(collected)

    def _needs_more_attendees(self, collected: dict) -> bool:
        if collected.get("attendees_skipped"):
            return False
        # Extra-attendee round only for Meet (or after the first invitee exists).
        if not (
            self._wants_attendees()
            or not _is_blank(collected.get("attendees"))
        ):
            return False
        return (
            not _is_blank(collected.get("attendees"))
            and not collected.get("attendees_done")
            and self._wants_attendees()
        )

    def questions_for(self, collected: dict) -> list[dict]:
        collected = collected or {}
        qs: list[dict] = []
        has_date = not _is_blank(collected.get("startDate"))
        has_time = not _is_blank(collected.get("startTime"))
        all_day = bool(collected.get("allDay"))

        # People-first only for sync-style calendar creates (INC-001). Meet still
        # collects title/when first, then the invitee round (confirmation tests).
        if (
            self.intent == "create_calendar_event"
            and self._needs_first_attendee(collected)
        ):
            return [{
                "field": "attendees", "fields": ["attendees"],
                "question": "Who should attend?",
                "input_type": "email_list", "placeholder": "name@example.com",
                "suggestions": [],
            }]

        if _is_blank(collected.get("title")):
            qs.append({
                "field": "title", "fields": ["title"],
                "question": self.field("title").question, "input_type": "text",
                "placeholder": "Client meeting", "suggestions": list(_EVENT_TITLES),
            })

        # An all-day occasion (birthday, anniversary) only needs a date -- never
        # ask for a start time or a duration/finish time.
        if all_day:
            if not has_date:
                qs.append({
                    "field": "startDate", "fields": ["startDate"],
                    "question": "Which day is it on?",
                    "input_type": "text", "placeholder": "22 June", "suggestions": [],
                })
        else:
            if not has_date and not has_time:
                qs.append({
                    "field": "start", "fields": ["startDate", "startTime"],
                    "question": "When would you like it — what day and start time?",
                    "input_type": "text", "placeholder": "tomorrow at 4 pm", "suggestions": [],
                })
            elif not has_time:
                qs.append({
                    "field": "startTime", "fields": ["startTime"],
                    "question": "What time should it start?",
                    "input_type": "text", "placeholder": "4 pm", "suggestions": [],
                })
            elif not has_date:
                qs.append({
                    "field": "startDate", "fields": ["startDate"],
                    "question": "Which day would you like it on?",
                    "input_type": "text", "placeholder": "tomorrow", "suggestions": [],
                })

            if _is_blank(collected.get("endTime")) and _is_blank(collected.get("duration")):
                qs.append({
                    "field": "end", "fields": ["endTime", "duration"],
                    "question": "How long would you like it to last, or when should it finish?",
                    "input_type": "text", "placeholder": "5 pm, or 1 hour", "suggestions": [],
                })

        # Attendees are required for Meet; sync-style calendar creates also need
        # a first invitee (asked up-front above). Extra "anyone else?" only for Meet.
        if self._needs_first_attendee(collected) and self.intent != "create_calendar_event":
            qs.append({
                "field": "attendees", "fields": ["attendees"],
                "question": "Who would you like to invite? Pop in at least one email address.",
                "input_type": "email_list", "placeholder": "name@example.com", "suggestions": [],
            })
        elif not qs and self._needs_more_attendees(collected):
            # Only once the meeting itself is fully specified — never interleave
            # "anyone else?" with a still-missing end time.
            qs.append({
                "field": "attendees_more", "fields": ["attendees_done"],
                "question": "Anyone else you'd like to invite? Add another email address, or just say no.",
                "input_type": "text", "placeholder": "no", "suggestions": [],
            })
        return qs

    def is_complete(self, collected: dict) -> bool:
        collected = collected or {}
        if _is_blank(collected.get("title")) or _is_blank(collected.get("startDate")):
            return False
        if not collected.get("allDay"):
            if _is_blank(collected.get("startTime")):
                return False
            if _is_blank(collected.get("endTime")) and _is_blank(collected.get("duration")):
                return False
        if self._needs_first_attendee(collected) or self._needs_more_attendees(collected):
            return False
        return True

    def compile(self, collected: dict, now: datetime, timezone: str | None = None) -> dict:
        collected = collected or {}
        start_date = slot_filler.resolve_date(collected.get("startDate"), now)
        if not start_date:
            return {}

        all_day = bool(collected.get("allDay"))
        start_dt = None
        end_dt = None
        if all_day:
            # Anchor recurrence math at local midnight; the payload itself uses
            # all_day_date (a bare date), never start/end datetimes.
            y, mo, d = (int(x) for x in start_date.split("-"))
            start_dt = datetime(y, mo, d)
        else:
            start_hm = collected.get("startTime")
            if not start_hm:
                return {}
            start_dt = _combine(start_date, start_hm)

            if not _is_blank(collected.get("endTime")):
                end_date = slot_filler.resolve_date(
                    collected.get("endDate") or collected.get("startDate"), now) or start_date
                end_dt = _combine(end_date, collected["endTime"])
                if end_dt and start_dt and end_dt <= start_dt:
                    end_dt = end_dt + timedelta(days=1)
            elif not _is_blank(collected.get("duration")):
                minutes = collected["duration"]
                if isinstance(minutes, str):
                    minutes = slot_filler.parse_duration(minutes)
                if minutes:
                    end_dt = start_dt + timedelta(minutes=int(minutes))

        payload: dict = {"title": collected.get("title")}
        if all_day:
            payload["all_day_date"] = start_date
        else:
            if start_dt:
                payload["start"] = start_dt.isoformat()
            if end_dt:
                payload["end"] = end_dt.isoformat()
            if timezone and (payload.get("start") or payload.get("end")):
                payload["timezone"] = timezone
        if not _is_blank(collected.get("location")):
            payload["location"] = collected["location"]
        if not _is_blank(collected.get("description")):
            payload["description"] = collected["description"]
        if not _is_blank(collected.get("attendees")):
            payload["attendees"] = collected["attendees"]
        if self.intent == "create_calendar_event" and not _is_blank(collected.get("add_meet")):
            payload["add_meet"] = True
        event_tz = collected.get("timezone") or timezone
        if not all_day and event_tz and (payload.get("start") or payload.get("end")):
            payload["timezone"] = event_tz
        recurrence = _compile_recurrence(collected, now, start_dt)
        if recurrence:
            payload["recurrence"] = recurrence
        reminder = _compile_reminder(collected)
        if reminder is not None:
            payload["reminder_minutes"] = reminder
        return payload


def _combine(iso_date: str, hm: str) -> datetime | None:
    try:
        h, m = (int(x) for x in str(hm).split(":")[:2])
        y, mo, d = (int(x) for x in iso_date.split("-"))
        return datetime(y, mo, d, h, m)
    except (ValueError, TypeError):
        return None


class _ReminderSchema(IntentSchema):
    """A reminder: what to be reminded about, and when.

    Google dropped standalone Reminders into Tasks, whose ``due`` field discards
    the time of day — so a timed reminder is a short calendar event with a popup
    firing *at* the moment it is due. It shares ``calendar_create_event`` with
    ``create_calendar_event``, which is why it is keyed by intent, not by tool.
    """

    default_minutes = 15

    def questions_for(self, collected: dict) -> list[dict]:
        collected = collected or {}
        qs: list[dict] = []
        has_date = not _is_blank(collected.get("startDate"))
        has_time = not _is_blank(collected.get("startTime"))

        if _is_blank(collected.get("title")):
            qs.append({
                "field": "title", "fields": ["title"],
                "question": "What should I remind you about?",
                "input_type": "text", "placeholder": "Call the dentist",
                "suggestions": list(_REMINDER_TITLES),
            })

        if not has_date and not has_time:
            qs.append({
                "field": "start", "fields": ["startDate", "startTime"],
                "question": "When should I remind you?",
                "input_type": "text", "placeholder": "tomorrow at 4 pm", "suggestions": [],
            })
        elif not has_time:
            qs.append({
                "field": "startTime", "fields": ["startTime"],
                "question": "What time should I remind you?",
                "input_type": "text", "placeholder": "4 pm", "suggestions": [],
            })
        elif not has_date:
            qs.append({
                "field": "startDate", "fields": ["startDate"],
                "question": "Which day should I remind you?",
                "input_type": "text", "placeholder": "tomorrow", "suggestions": [],
            })
        return qs

    def is_complete(self, collected: dict) -> bool:
        collected = collected or {}
        return not any(_is_blank(collected.get(k)) for k in ("title", "startDate", "startTime"))

    def compile(self, collected: dict, now: datetime, timezone: str | None = None) -> dict:
        collected = collected or {}
        start_date = slot_filler.resolve_date(collected.get("startDate"), now)
        start_dt = _combine(start_date, collected.get("startTime")) if start_date else None
        if not start_dt:
            return {}

        minutes = collected.get("duration") or self.default_minutes
        if isinstance(minutes, str):
            minutes = slot_filler.parse_duration(minutes) or self.default_minutes
        end_dt = _combine(start_date, collected["endTime"]) if not _is_blank(collected.get("endTime")) else None
        if end_dt is None or end_dt <= start_dt:
            end_dt = start_dt + timedelta(minutes=int(minutes))

        payload = {
            "title": collected.get("title"),
            "start": start_dt.isoformat(),
            "end": end_dt.isoformat(),
            # Notify at the moment it is due rather than the calendar's default
            # "10 minutes before" — otherwise "remind me at 4" pings at 3:50.
            "reminder_minutes": 0,
        }
        if timezone:
            payload["timezone"] = timezone
        if not _is_blank(collected.get("description")):
            payload["description"] = collected["description"]
        return payload
# --- recurrence / reminder: shared by _CalendarSchema and _UpdateEventSchema ---

_RECURRENCE_FREQS = ("daily", "weekly", "monthly", "yearly")
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_BUSINESS_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday")


def _normalize_freq(value) -> str | None:
    v = str(value or "").strip().lower()
    return v if v in _RECURRENCE_FREQS else None


def _normalize_days_of_week(value) -> list[str] | None:
    if _is_blank(value):
        return None
    if isinstance(value, (list, tuple)):
        days = [str(d).strip().lower() for d in value]
    else:
        s = str(value).strip().lower()
        if s in ("weekdays", "business days", "workdays", "work days"):
            return list(_BUSINESS_DAYS)
        if s in ("weekends", "weekend"):
            return ["saturday", "sunday"]
        days = [d.strip() for d in re.split(r"[,/&]|\band\b", s) if d.strip()]
    days = [d for d in days if d in _WEEKDAYS]
    return days or None


def _compile_recurrence(collected: dict, now: datetime, start_dt: datetime | None) -> dict | None:
    """Turn the granular recurrence* fields into a provider-agnostic pattern.

    Returns ``None`` when the user never mentioned recurrence at all, so a
    plain one-off event never gets a ``recurrence`` key.
    """
    freq = _normalize_freq(collected.get("recurrenceFreq"))
    if not freq:
        return None
    interval = collected.get("recurrenceInterval") or 1
    rec: dict = {"freq": freq, "interval": int(interval)}

    days = _normalize_days_of_week(collected.get("recurrenceDaysOfWeek"))
    setpos = collected.get("recurrenceSetpos")
    if freq == "weekly" and days:
        rec["days_of_week"] = days

    if freq in ("monthly", "yearly"):
        # "every first Monday" -> nth weekday of the month (BYDAY=1MO).
        if not _is_blank(setpos) and days:
            rec["setpos"] = int(setpos)
            rec["days_of_week"] = [days[0]]
        else:
            day_of_month = collected.get("recurrenceDayOfMonth")
            if _is_blank(day_of_month) and start_dt:
                day_of_month = start_dt.day
            if day_of_month:
                rec["day_of_month"] = int(day_of_month)

    count = collected.get("recurrenceCount")
    end_date = collected.get("recurrenceEndDate")
    if not _is_blank(count):
        rec["end"] = {"type": "after", "count": int(count)}
    elif not _is_blank(end_date):
        resolved = slot_filler.resolve_date(end_date, now) or end_date
        rec["end"] = {"type": "on_date", "date": resolved}
    else:
        rec["end"] = {"type": "never"}
    return rec


def _compile_recurrence_change(collected: dict, now: datetime) -> dict | None:
    """For UPDATES: the recurrence fields the user actually changed.

    Unlike :func:`_compile_recurrence`, the frequency may be absent — "make it
    Tuesday" changes only the day. The result is then merged onto the event's
    existing rule at the connector (which knows the current frequency), so the
    old rule is replaced rather than left in place. Returns ``None`` only when
    the user mentioned no recurrence at all, so a plain time/place edit never
    touches recurrence.
    """
    freq = _normalize_freq(collected.get("recurrenceFreq"))
    days = _normalize_days_of_week(collected.get("recurrenceDaysOfWeek"))
    interval = collected.get("recurrenceInterval")
    setpos = collected.get("recurrenceSetpos")
    day_of_month = collected.get("recurrenceDayOfMonth")
    count = collected.get("recurrenceCount")
    end_date = collected.get("recurrenceEndDate")
    if all(_is_blank(x) for x in (freq, days, interval, setpos, day_of_month, count, end_date)):
        return None

    change: dict = {}
    if freq:
        change["freq"] = freq
    if not _is_blank(interval):
        change["interval"] = int(interval)
    if days:
        change["days_of_week"] = days
    if not _is_blank(setpos):
        change["setpos"] = int(setpos)
    if not _is_blank(day_of_month):
        change["day_of_month"] = int(day_of_month)
    if not _is_blank(count):
        change["end"] = {"type": "after", "count": int(count)}
    elif not _is_blank(end_date):
        change["end"] = {"type": "on_date", "date": slot_filler.resolve_date(end_date, now) or end_date}
    return change or None


def _compile_reminder(collected: dict) -> int | None:
    value = collected.get("reminderMinutes")
    if _is_blank(value):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _check_recurrence_freq(collected: dict) -> str | None:
    value = collected.get("recurrenceFreq")
    if not _is_blank(value) and _normalize_freq(value) is None:
        return "I didn't quite catch how often to repeat this — you could say daily, weekly, monthly, or yearly."
    return None


def _check_recurrence_interval(collected: dict) -> str | None:
    value = collected.get("recurrenceInterval")
    if _is_blank(value):
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        return "The repeat interval needs to be a positive number, like 1 or 2."
    return None


def _check_recurrence_count(collected: dict) -> str | None:
    value = collected.get("recurrenceCount")
    if _is_blank(value):
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        return "The number of times to repeat it needs to be a positive number."
    return None


def _check_recurrence_end_conflict(collected: dict) -> str | None:
    if not _is_blank(collected.get("recurrenceCount")) and not _is_blank(collected.get("recurrenceEndDate")):
        return "Could you give me either how many times to repeat it or an end date — just not both?"
    return None


def _check_reminder_minutes(collected: dict) -> str | None:
    value = collected.get("reminderMinutes")
    if _is_blank(value):
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        return "The reminder should be a non-negative number of minutes, like 15 — or say 'none' to turn it off."
    return None


_CALENDAR_VALIDATORS = [
    ValidationRule("recurrence_freq", _check_recurrence_freq),
    ValidationRule("recurrence_interval", _check_recurrence_interval),
    ValidationRule("recurrence_count", _check_recurrence_count),
    ValidationRule("recurrence_end_conflict", _check_recurrence_end_conflict),
    ValidationRule("reminder_minutes", _check_reminder_minutes),
]

# User-facing validation messages for the time checks (kept as constants so tests
# and the collect flow agree on the exact wording).
PAST_DATE_MSG = "That date has already passed — pick a future date and I'll get it scheduled."
PAST_TIME_MSG = (
    "The selected time has already passed. Would you like to schedule it for a future time instead?"
)
ZERO_DURATION_MSG = "A meeting needs to last longer than zero minutes — how long should it be?"
INVERTED_END_MSG = "The end time can't be before the start time — what time should it end?"


def calendar_time_errors(collected: dict, now: datetime, *, allow_past: bool = False) -> list[str]:
    """Time-sanity checks a calendar create/update must pass BEFORE it is executed.

    Runs on the *collected* fields (not the compiled payload) so it sees the
    user's real intent before ``compile`` silently rolls an ``end <= start`` to
    the next day. Catches three broken cases the connector would otherwise accept:

    * a start in the past — a past calendar date, or today at a time already gone
      (``allow_past`` opts out, for a backend that permits backfilling history);
    * a non-positive duration;
    * an end at or before the start (an overnight event is still expressible by
      giving an explicit end date, which makes the end resolve to a later day).

    Returns a list of user-facing messages (empty when the times are fine). The
    comparison is done in the app's local wall-clock: ``now`` is tz-aware but the
    combined start/end are naive local times, so ``now`` is dropped to naive.
    """
    collected = collected or {}
    now_naive = now.replace(tzinfo=None) if now.tzinfo else now

    start_date = slot_filler.resolve_date(collected.get("startDate"), now)
    if not start_date:
        return []  # nothing time-like collected yet (e.g. a title-only update)

    start_hm = collected.get("startTime")
    has_time = not _is_blank(start_hm)
    # A day anchor for the past-DATE check, whether or not a clock time was given.
    day_anchor = _combine(start_date, start_hm if has_time else "00:00")
    start_dt = _combine(start_date, start_hm) if has_time else None
    if day_anchor is None:
        return []

    if not allow_past:
        if day_anchor.date() < now_naive.date():
            return [PAST_DATE_MSG]
        if start_dt is not None and start_dt < now_naive:
            return [PAST_TIME_MSG]

    if start_dt is None:
        return []

    end_dt = None
    if not _is_blank(collected.get("endTime")):
        end_date = slot_filler.resolve_date(
            collected.get("endDate") or collected.get("startDate"), now
        ) or start_date
        end_dt = _combine(end_date, collected["endTime"])
    elif not _is_blank(collected.get("duration")):
        minutes = collected["duration"]
        if isinstance(minutes, str):
            minutes = slot_filler.parse_duration(minutes)
        if minutes is not None and int(minutes) <= 0:
            return [ZERO_DURATION_MSG]
        if minutes:
            end_dt = start_dt + timedelta(minutes=int(minutes))

    if end_dt is not None and end_dt <= start_dt:
        return [INVERTED_END_MSG]
    return []


class _CancelEventSchema(IntentSchema):
    """Cancel/delete a calendar event by title (resolved to event_id at collect time)."""

    def compile(self, collected: dict, now: datetime, timezone: str | None = None) -> dict:
        collected = collected or {}
        payload: dict = {"calendar_id": collected.get("calendar_id") or "primary"}
        if not _is_blank(collected.get("event_id")):
            payload["event_id"] = collected["event_id"]
        if not _is_blank(collected.get("title")):
            payload["title"] = collected["title"]
        # Recurring-delete scope: "instance" (default) | "following" | "series".
        # Only set when the scoped-cancel flow resolved a choice (see
        # collect_service's pending_delete_scope), so a plain delete is unchanged.
        if collected.get("delete_scope") in ("instance", "following", "series"):
            payload["delete_scope"] = collected["delete_scope"]
        return payload


class _UpdateEventSchema(IntentSchema):
    """Update/reschedule an event identified by title (resolved at collect time)."""

    def questions_for(self, collected: dict) -> list[dict]:
        collected = collected or {}
        qs: list[dict] = []
        if _is_blank(collected.get("title")) and _is_blank(collected.get("event_id")):
            qs.append({
                "field": "title", "fields": ["title", "event_id"],
                "question": "Which one would you like me to change?",
                "input_type": "text", "placeholder": "Client meeting",
                "suggestions": list(_EVENT_TITLES),
            })
        has_change = self._has_change(collected)
        if not has_change:
            qs.append({
                "field": "start", "fields": ["startDate", "startTime", "endTime", "duration"],
                "question": "What would you like to change — the time, the day, or where it is?",
                "input_type": "text", "placeholder": "move to 3 pm tomorrow",
                "suggestions": [],
            })
        return qs

    # A change can be to the time/date/place/title OR to how it repeats (change
    # the recurring day/frequency, add or move a reminder) — a recurrence-only
    # edit like "make it Tuesday" is a complete, actionable update on its own.
    _CHANGE_FIELDS = (
        "startDate", "startTime", "endTime", "duration", "location", "newTitle",
        "recurrenceFreq", "recurrenceInterval", "recurrenceDaysOfWeek", "recurrenceSetpos",
        "recurrenceDayOfMonth", "recurrenceCount", "recurrenceEndDate", "reminderMinutes",
    )

    def _has_change(self, collected: dict) -> bool:
        # Adding an attendee ("add Rizwan to that meeting") is itself a complete,
        # actionable change even with no time/place/title edit — see compile().
        if not _is_blank((collected or {}).get("attendees")):
            return True
        return any(not _is_blank(collected.get(k)) for k in self._CHANGE_FIELDS)

    def is_complete(self, collected: dict) -> bool:
        collected = collected or {}
        if _is_blank(collected.get("title")) and _is_blank(collected.get("event_id")):
            return False
        return self._has_change(collected)

    def compile(self, collected: dict, now: datetime, timezone: str | None = None) -> dict:
        collected = collected or {}
        payload: dict = {"calendar_id": collected.get("calendar_id") or "primary"}
        if not _is_blank(collected.get("event_id")):
            payload["event_id"] = collected["event_id"]
        if not _is_blank(collected.get("title")):
            payload["title"] = collected["title"]
        if not _is_blank(collected.get("newTitle")):
            payload["title"] = collected["newTitle"]

        start_date = slot_filler.resolve_date(collected.get("startDate"), now)
        start_hm = collected.get("startTime")
        start_dt = None
        if start_date and start_hm:
            start_dt = _combine(start_date, start_hm)
            if start_dt:
                payload["start"] = start_dt.isoformat()
        if not _is_blank(collected.get("endTime")):
            end_date = slot_filler.resolve_date(
                collected.get("endDate") or collected.get("startDate"), now
            ) or start_date
            if end_date:
                end_dt = _combine(end_date, collected["endTime"])
                if end_dt:
                    payload["end"] = end_dt.isoformat()
        elif not _is_blank(collected.get("duration")) and payload.get("start"):
            minutes = collected["duration"]
            if isinstance(minutes, str):
                minutes = slot_filler.parse_duration(minutes)
            if minutes:
                start_dt = datetime.fromisoformat(payload["start"])
                payload["end"] = (start_dt + timedelta(minutes=int(minutes))).isoformat()

        # Time-only / duration-only follow-ups ("update it for 2–3 PM", "make it
        # 1 hour") often have no startDate in the message. Pass the partial clock
        # fields through so the calendar connector can merge them onto the LIVE
        # event's date — otherwise the PATCH body has no start/end and Google
        # silently no-ops while we still report success.
        if not payload.get("start") and not _is_blank(start_hm):
            payload["start_time"] = start_hm
        if not payload.get("end") and not _is_blank(collected.get("endTime")):
            payload["end_time"] = collected["endTime"]
        if not payload.get("end") and not _is_blank(collected.get("duration")):
            minutes = collected["duration"]
            if isinstance(minutes, str):
                minutes = slot_filler.parse_duration(minutes)
            if minutes:
                payload["duration_minutes"] = int(minutes)

        if not _is_blank(collected.get("location")):
            payload["location"] = collected["location"]
        event_tz = collected.get("timezone") or timezone
        if event_tz and (payload.get("start") or payload.get("end")
                         or payload.get("start_time") or payload.get("end_time")
                         or payload.get("duration_minutes")):
            payload["timezone"] = event_tz
        # An update carries only the recurrence fields that CHANGED (frequency
        # may be absent, e.g. "make it Tuesday"); the connector merges this onto
        # the event's existing rule and replaces it, so the old rule never lingers.
        recurrence = _compile_recurrence_change(collected, now)
        if recurrence:
            payload["recurrence"] = recurrence
        reminder = _compile_reminder(collected)
        if reminder is not None:
            payload["reminder_minutes"] = reminder
        # Attendees on an update are MERGED onto the event's existing guest list
        # (never replace it): the connector adds or removes these against what's
        # already there. ``attendees_mode`` ("add" default, or "remove") signals
        # which merge; a plain edit that carries no attendees leaves the guest
        # list untouched.
        attendees = collected.get("attendees")
        if not _is_blank(attendees):
            payload["attendees"] = list(attendees) if isinstance(attendees, list) else [attendees]
            payload["attendees_mode"] = "remove" if collected.get("attendees_mode") == "remove" else "add"
        return payload


class _FreeTimeSchema(IntentSchema):
    """Free/busy lookup for a time window."""

    def questions_for(self, collected: dict) -> list[dict]:
        collected = collected or {}
        qs: list[dict] = []
        if _is_blank(collected.get("startDate")) and _is_blank(collected.get("startTime")):
            qs.append({
                "field": "start", "fields": ["startDate", "startTime"],
                "question": "When should I check your availability?",
                "input_type": "text", "placeholder": "tomorrow at 3 pm",
                "suggestions": [],
            })
        elif _is_blank(collected.get("startTime")):
            qs.append({
                "field": "startTime", "fields": ["startTime"],
                "question": "What time should I check?",
                "input_type": "text", "placeholder": "3 pm",
                "suggestions": [],
            })
        return qs

    def is_complete(self, collected: dict) -> bool:
        collected = collected or {}
        if not _is_blank(collected.get("startDate")):
            return True
        return not _is_blank(collected.get("startTime"))

    def compile(self, collected: dict, now: datetime, timezone: str | None = None) -> dict:
        collected = collected or {}
        iso = slot_filler.resolve_date(collected.get("startDate"), now) or _today_iso(now)
        y, mo, d = (int(x) for x in iso.split("-"))
        tz = now.tzinfo or _timezone.utc
        start_hm = collected.get("startTime") or "09:00"
        start_dt = _combine(iso, start_hm) or datetime(y, mo, d, 9, 0)
        # Google freebusy requires RFC3339 with an offset; naive ISO → HTTP 400.
        if start_dt.tzinfo is None:
            start_dt = start_dt.replace(tzinfo=tz)
        end_dt = start_dt + timedelta(hours=1)
        if collected.get("endTime"):
            end_date = slot_filler.resolve_date(collected.get("endDate") or iso, now) or iso
            end_dt = _combine(end_date, collected["endTime"]) or end_dt
            if end_dt.tzinfo is None:
                end_dt = end_dt.replace(tzinfo=tz)
        elif collected.get("duration"):
            minutes = collected["duration"]
            if isinstance(minutes, str):
                minutes = slot_filler.parse_duration(minutes)
            if minutes:
                end_dt = start_dt + timedelta(minutes=int(minutes))
        return {
            "time_min": start_dt.isoformat(),
            "time_max": end_dt.isoformat(),
            "calendar_ids": ["primary"],
        }


class _CalendarListSchema(IntentSchema):
    """Read a window of calendar events. No required fields — defaults to today.

    A request like "what do I have today" completes from the first message and
    goes straight to the read-only preview; ``compile`` turns the (optional)
    collected date/range into the connector's ``time_min``/``time_max`` window.
    """

    def compile(self, collected: dict, now: datetime, timezone: str | None = None) -> dict:
        collected = collected or {}
        iso = slot_filler.resolve_date(collected.get("startDate"), now) or _today_iso(now)
        y, mo, d = (int(x) for x in iso.split("-"))
        tz = now.tzinfo or _timezone.utc
        start_dt = datetime(y, mo, d, 0, 0, 0, tzinfo=tz)
        span = 7 if collected.get("range") == "week" else 1
        end_dt = start_dt + timedelta(days=span)
        return {
            "time_min": start_dt.isoformat(),
            "time_max": end_dt.isoformat(),
            "max_results": 20,
        }


def _today_iso(now: datetime) -> str:
    return (now or datetime.now()).date().isoformat()


# --- the registry ----------------------------------------------------------

def _recurrence_reminder_fields() -> list[Field]:
    """Optional fields shared by create and update — never required, so a
    plain one-off meeting is never asked about recurrence or reminders."""
    return [
        Field("timezone", "Which timezone should this use? (optional)", "text", "Asia/Kolkata"),
        Field("reminderMinutes",
              "How long before would you like a nudge? (optional; say 'none' to turn reminders off)",
              "text", "15"),
        Field("recurrenceFreq",
              "How often should it repeat? (optional — daily, weekly, monthly, or yearly)",
              "text", "weekly"),
        Field("recurrenceInterval", "Every how many days/weeks/months? (optional, default 1)", "text", "2"),
        Field("recurrenceDaysOfWeek",
              "Which day(s) of the week? (optional; e.g. Monday, Wednesday, or 'weekdays')",
              "text", "monday, wednesday"),
        Field("recurrenceDayOfMonth", "Which day of the month? (optional, for monthly/yearly)", "text", "15"),
        Field("recurrenceSetpos",
              "Which occurrence in the month? (optional; 1=first … 5=fifth, -1=last, e.g. 'first Monday')",
              "text", "1"),
        Field("recurrenceCount", "How many times should it repeat? (optional — leave blank for no end / an end date)", "text", "10"),
        Field("recurrenceEndDate", "When should it stop repeating? (optional)", "text", "2026-12-31"),
    ]


def _calendar_fields(meet: bool = False) -> list[Field]:
    fields = [
        Field("title", "What shall I call it?", "text", "Client meeting", _EVENT_TITLES),
        Field("startDate", "Which day would you like it on?", "text", "tomorrow"),
        Field("startTime", "What time should it start?", "text", "4 pm"),
        Field("endTime", "And what time should it finish?", "text", "5 pm"),
        Field("duration", "How long would you like it to last?", "text", "1 hour"),
        Field("location", "Whereabouts is it? (optional)", "text", "Office"),
        Field("attendees", "Who would you like to invite?", "email_list", "name@example.com"),
    ]
    fields.extend(_recurrence_reminder_fields())
    return fields


_SCHEMAS: list[IntentSchema] = [
    _CalendarSchema(
        intent="create_calendar_event", tool="calendar_create_event", mode="write",
        fields=_calendar_fields(), requirements=[], extractor="calendar",
        validators=_CALENDAR_VALIDATORS,
    ),
    _CalendarSchema(
        intent="create_meeting", tool="meet_create_meeting", mode="write",
        fields=_calendar_fields(meet=True), requirements=[], extractor="calendar",
        validators=_CALENDAR_VALIDATORS,
    ),
    _ReminderSchema(
        intent="create_reminder", tool="calendar_create_event", mode="write",
        fields=[
            Field("title", "What should I remind you about?", "text", "Call the dentist", _REMINDER_TITLES),
            Field("startDate", "Which day should I remind you?", "text", "tomorrow"),
            Field("startTime", "What time should I remind you?", "text", "4 pm"),
        ],
        requirements=[], extractor="reminder",
    ),
    _CancelEventSchema(
        intent="cancel_calendar_event", tool="calendar_cancel_event", mode="write",
        fields=[
            Field("title", "Which event should I cancel?", "text", "Client meeting", _EVENT_TITLES),
        ],
        requirements=[
            Requirement(
                "title",
                ("title", "event_id"),
                "Which event should I cancel?",
                "text",
                "Client meeting",
            ),
        ],
        extractor="cancel_event",
    ),
    _UpdateEventSchema(
        intent="update_calendar_event", tool="calendar_update_event", mode="write",
        fields=[
            Field("title", "Which one would you like me to change?", "text", "Client meeting", _EVENT_TITLES),
            Field("newTitle", "What would you like to call it now?", "text", "Client meeting"),
            Field("startDate", "Which day shall I move it to?", "text", "tomorrow"),
            Field("startTime", "What time should it start?", "text", "3 pm"),
            Field("endTime", "And what time should it finish?", "text", "4 pm"),
            Field("duration", "How long should it last?", "text", "1 hour"),
            Field("location", "Whereabouts is it now?", "text", "Office"),
            *_recurrence_reminder_fields(),
        ],
        requirements=[],
        extractor="update_event",
        validators=_CALENDAR_VALIDATORS,
    ),
    _FreeTimeSchema(
        intent="find_free_time", tool="calendar_find_free_time", mode="read",
        fields=[
            Field("startDate", "Which day should I check?", "text", "tomorrow"),
            Field("startTime", "What time?", "text", "3 pm"),
            Field("endTime", "Until what time?", "text", "5 pm"),
            Field("duration", "For how long?", "text", "1 hour"),
        ],
        requirements=[],
        extractor="calendar_free",
    ),
    IntentSchema(
        intent="list_calendars", tool="calendar_list_calendars", mode="read",
        fields=[], requirements=[], extractor="none",
    ),
    _CalendarListSchema(
        intent="list_events", tool="calendar_list_events", mode="read",
        fields=[
            Field("startDate", "Which day should I check? (optional — defaults to today)", "text", "today"),
            Field("range", "A single day or the whole week?", "text", "today"),
        ],
        requirements=[], extractor="calendar_list",
    ),
    IntentSchema(
        # Gmail itself is read-only (see gmail_connector.py) and never executes
        # this -- collect_service._route_by_connection intercepts a resolved
        # `gmail_send_message` before it ever reaches the connector. This entry
        # must stay regardless: `_MS_TWINS` below derives Outlook Mail's own,
        # independent send capability from this exact schema at import time, so
        # deleting it would silently break Outlook-only send too.
        intent="send_email", tool="gmail_send_message", mode="write",
        fields=[
            Field("to", "Who should receive the email?", "email_list", "name@example.com"),
            Field("subject", "What subject should I use?", "text", "Deployment update"),
            Field("body", "What should the email say?", "textarea", "Write the message body"),
        ],
        requirements=[
            Requirement("to", ("to",), "Who should receive the email?", "email_list", "name@example.com"),
            Requirement("subject", ("subject",), "What subject should I use?", "text", "Deployment update"),
            Requirement("body", ("body",), "What should the email say?", "textarea", "Write the message body"),
        ],
    ),
    IntentSchema(
        intent="create_task", tool="tasks_create_task", mode="write",
        fields=[Field("title", "What task should I create?", "text", "Follow up with client")],
        requirements=[Requirement("title", ("title",), "What task should I create?", "text", "Follow up with client")],
    ),
    IntentSchema(
        intent="create_contact", tool="contacts_create_contact", mode="write",
        fields=[
            Field("given_name", "What is the contact's first name?", "text", "Alex"),
            Field("family_name", "What is their last name? (optional)", "text", "Smith"),
            Field("phone", "What phone number should I save? (optional)", "text", "98765 43210"),
            Field("email", "What email should I save? (optional)", "email", "alex@example.com"),
        ],
        # Google Contacts accepts name-only and phone-only contacts — email is
        # optional. Name is the only hard requirement.
        requirements=[
            Requirement("given_name", ("given_name",), "What is the contact's first name?", "text", "Alex"),
        ],
        extractor="contact",
    ),
    IntentSchema(
        intent="search_emails", tool="gmail_search_messages", mode="read",
        fields=[Field("query", "What should I search your inbox for?", "text", "invoices from Acme")],
        requirements=[Requirement("query", ("query",), "What should I search your inbox for?", "text", "invoices from Acme")],
    ),
    IntentSchema(
        intent="list_unread", tool="gmail_list_unread", mode="read", fields=[], requirements=[],
    ),
    IntentSchema(
        # "How many unread emails?" / "count my emails" -- a bare number, not a
        # list. `query` is always auto-filled by the router from the message
        # text (gmail_query.build_gmail_query), so this completes and answers
        # in one turn, same as `search_emails`.
        intent="count_messages", tool="gmail_count_messages", mode="read",
        fields=[Field("query", "What should I count?", "text", "is:unread")],
        requirements=[Requirement("query", ("query",), "What should I count?", "text", "is:unread")],
    ),
    IntentSchema(
        # Lists the Drafts folder (read) -- distinct from the old "create a
        # draft" write intent, which no longer exists for Gmail.
        intent="list_drafts", tool="gmail_list_drafts", mode="read", fields=[], requirements=[],
    ),
    IntentSchema(
        # List Google Tasks. Defaults to the "@default" task list — no required
        # input — so "what are my tasks" completes and runs straight away.
        intent="list_tasks", tool="tasks_list_tasks", mode="read", fields=[], requirements=[],
    ),
    IntentSchema(
        # `title` names the task to act on; it is resolved to a task_id at collect
        # time (collect_service._resolve_task_payload), like calendar cancel/update.
        # `complete_all` covers bulk "mark everything/all as done".
        intent="complete_task", tool="tasks_complete_task", mode="write",
        fields=[
            Field("title", "Which task should I mark done?", "text", "Buy milk"),
            Field("complete_all", "Mark every incomplete task done?", "bool", "yes"),
            Field("task_ids", "Task ids to complete", "text", ""),
        ],
        requirements=[Requirement("title", ("title", "task_id", "complete_all", "task_ids"),
                                  "Which task should I mark done?", "text", "Buy milk")],
    ),
    IntentSchema(
        intent="update_task", tool="tasks_update_task", mode="write",
        fields=[
            Field("title", "Which task should I update?", "text", "Buy milk"),
            Field("newTitle", "What should the new title be?", "text", "Buy oat milk"),
            Field("notes", "What notes should I set?", "textarea", "Get the barista blend"),
            Field("due", "When is it due?", "text", "tomorrow at 5pm"),
        ],
        requirements=[
            Requirement("title", ("title", "task_id"), "Which task should I update?", "text", "Buy milk"),
            Requirement("change", ("newTitle", "notes", "due"),
                        "What should I change — a new title, notes, or due time?", "text", "Buy oat milk"),
        ],
    ),
    IntentSchema(
        intent="delete_task", tool="tasks_delete_task", mode="write",
        fields=[Field("title", "Which task should I delete?", "text", "Buy milk")],
        requirements=[Requirement("title", ("title", "task_id"),
                                  "Which task should I delete?", "text", "Buy milk")],
    ),
    IntentSchema(
        intent="search_contacts", tool="contacts_search_contacts", mode="read",
        fields=[Field("query", "Whose contact should I look up?", "text", "Alex")],
        requirements=[Requirement("query", ("query",), "Whose contact should I look up?", "text", "Alex")],
    ),
    IntentSchema(
        # "list/show my contacts", "get me the contact list" -> the whole address
        # book, not a name search. No required fields, so it executes immediately.
        intent="list_contacts", tool="contacts_list_contacts", mode="read",
        fields=[], requirements=[],
    ),
    # --- Microsoft-only services (no Google twin; route directly when connected) ---
    IntentSchema(
        intent="create_note", tool="onenote_create_page", mode="write",
        fields=[
            Field("title", "What should the note be titled?", "text", "Meeting notes"),
            Field("content", "What should the note say?", "textarea", "Write the note body"),
        ],
        requirements=[
            Requirement("title", ("title",), "What should the note be titled?", "text", "Meeting notes"),
        ],
    ),
    IntentSchema(
        intent="list_notes", tool="onenote_list_pages", mode="read", fields=[], requirements=[],
    ),
    IntentSchema(
        intent="list_notebooks", tool="onenote_list_notebooks", mode="read", fields=[], requirements=[],
    ),
    IntentSchema(
        intent="search_notes", tool="onenote_search_pages", mode="read",
        fields=[Field("query", "What should I search your notes for?", "text", "project ideas")],
        requirements=[Requirement("query", ("query",), "What should I search your notes for?", "text", "project ideas")],
    ),
    IntentSchema(
        # Teams reads work only on an org account with admin consent; on a personal
        # account these return a friendly upstream error rather than data.
        intent="list_team_chats", tool="microsoft_teams_list_chats", mode="read", fields=[], requirements=[],
    ),
    IntentSchema(
        intent="list_joined_teams", tool="microsoft_teams_list_teams", mode="read", fields=[], requirements=[],
    ),
    IntentSchema(
        # Graph needs opaque team_id/channel_id, not a channel name — there is no
        # name-to-id resolution today, so this only completes when those ids are
        # already known (e.g. supplied by an earlier step or explicitly named).
        intent="notify_team_channel", tool="microsoft_teams_send_channel_message", mode="write",
        fields=[
            Field("team_id", "Which Team should I post to? (team id)", "text", ""),
            Field("channel_id", "Which channel should I post to? (channel id)", "text", ""),
            Field("content", "What should the message say?", "textarea", "Meeting details attached."),
        ],
        requirements=[
            Requirement("team_id", ("team_id",), "Which Team should I post to? (team id)", "text", ""),
            Requirement("channel_id", ("channel_id",), "Which channel should I post to? (channel id)", "text", ""),
            Requirement("content", ("content",), "What should the message say?", "textarea", ""),
        ],
    ),
    IntentSchema(
        intent="notify_team_chat", tool="microsoft_teams_send_chat_message", mode="write",
        fields=[
            Field("chat_id", "Which chat should I post to? (chat id)", "text", ""),
            Field("content", "What should the message say?", "textarea", "Meeting details attached."),
        ],
        requirements=[
            Requirement("chat_id", ("chat_id",), "Which chat should I post to? (chat id)", "text", ""),
            Requirement("content", ("content",), "What should the message say?", "textarea", ""),
        ],
    ),
    IntentSchema(
        intent="search_places", tool="maps_search_places", mode="read",
        fields=[Field("query", "What place or type of place should I search for?", "text", "cafes near me")],
        requirements=[Requirement("query", ("query",), "What place or type of place should I search for?", "text", "cafes near me")],
    ),
    IntentSchema(
        # "Where am I": the location field is auto-filled from the user's
        # coordinates (resolve_here), so it is never asked -- it completes and
        # runs straight away. The field must exist so compile() passes it through.
        intent="where_am_i", tool="maps_reverse_geocode", mode="read",
        fields=[Field("location", "Which coordinates?", "text", "19.07,72.87")],
        requirements=[],
    ),
    IntentSchema(
        intent="get_directions", tool="maps_get_directions", mode="read",
        fields=[
            Field("origin", "Where should the route start?", "text", "Mumbai Airport"),
            Field("destination", "Where should the route end?", "text", "Gateway of India"),
            # Optional (never asked): filled by the LLM for multi-stop / traffic
            # requests, and passed straight through to the connector.
            Field("intermediates", "Any stops along the way?", "place_list", "Dadar, Bandra"),
            Field("travel_mode", "How are you travelling?", "text", "DRIVE"),
            Field("traffic_aware", "Factor in current traffic?", "bool", "true"),
            Field("optimize_order", "Reorder the stops for the fastest route?", "bool", "true"),
        ],
        requirements=[
            Requirement("origin", ("origin",), "Where should the route start?", "text", "Mumbai Airport"),
            Requirement("destination", ("destination",), "Where should the route end?", "text", "Gateway of India"),
        ],
    ),
    IntentSchema(
        intent="weather_current", tool="weather_current", mode="read",
        fields=[Field("location", "Which city or place should I check?", "text", "Bengaluru")],
        requirements=[Requirement("location", ("location",), "Which city or place should I check?", "text", "Bengaluru")],
    ),
    IntentSchema(
        intent="weather_hourly", tool="weather_hourly", mode="read",
        fields=[
            Field("location", "Which city or place should I check?", "text", "Bengaluru"),
            Field("hours", "How many hours ahead?", "text", "18"),
            Field("focus", "Rain, temperature, wind, or humidity?", "text", "rain"),
        ],
        requirements=[Requirement("location", ("location",), "Which city or place should I check?", "text", "Bengaluru")],
    ),
    IntentSchema(
        intent="weather_forecast", tool="weather_forecast", mode="read",
        fields=[
            Field("location", "Which city or place should I forecast?", "text", "Bengaluru"),
            Field("days", "How many days?", "text", "5"),
            Field("scope", "Tomorrow, weekend, or a weekday?", "text", "tomorrow"),
            Field("focus", "Rain, temperature, wind, or humidity?", "text", "rain"),
        ],
        requirements=[Requirement("location", ("location",), "Which city or place should I forecast?", "text", "Bengaluru")],
    ),
    IntentSchema(
        # A composite trip plan. No hard requirements: the destination falls back
        # to the user's next calendar event with a location, and the origin to
        # their live location (resolve_here), so "when should I leave?" runs
        # straight away. The connector surfaces a friendly ask if it truly can't
        # find a destination or an origin.
        intent="plan_trip", tool="travel_plan_trip", mode="read",
        fields=[
            Field("destination", "Where would you like to go?", "text", "the office"),
            Field("origin", "Where are you starting from?", "text", "here"),
            Field("arrive_by", "By when do you need to arrive?", "text", "3:00 PM"),
            Field("travel_mode", "How are you travelling?", "text", "DRIVE"),
            Field("timezone", "Timezone", "text", ""),
        ],
        requirements=[],
    ),
]

# Microsoft twins of the Google intents. The intent/slots are identical to the
# Google versions -- provider is a routing detail (see
# collect_service._route_by_connection) -- so they are derived rather than
# re-declared, keeping the fields from drifting. Each needs its own intent,
# because state round-trips `intent` to rebuild the schema across turns, and its
# own tool, so execution hits the Microsoft connector. `_replace` preserves the
# source schema's class (and thus its compile()/extractor), so a calendar twin
# behaves exactly like its Google original.
from dataclasses import replace as _replace  # noqa: E402

_MS_TWINS = {
    # Mail: Gmail -> Outlook Mail.
    "gmail_send_message": ("send_email_outlook", "outlook_mail_send_message"),
    "gmail_search_messages": ("search_emails_outlook", "outlook_mail_search_messages"),
    "gmail_list_unread": ("list_unread_outlook", "outlook_mail_list_unread"),
    "gmail_count_messages": ("count_messages_outlook", "outlook_mail_count_messages"),
    # Calendar: Google Calendar -> Outlook Calendar. `meet_create_meeting` maps to
    # a dedicated Outlook capability that adds a Teams online meeting (the Google
    # Meet equivalent), so it needs its own tool distinct from a plain event.
    "calendar_create_event": ("create_calendar_event_outlook", "outlook_calendar_create_event"),
    "meet_create_meeting": ("create_meeting_outlook", "outlook_calendar_create_meeting"),
    "calendar_update_event": ("update_calendar_event_outlook", "outlook_calendar_update_event"),
    "calendar_cancel_event": ("cancel_calendar_event_outlook", "outlook_calendar_cancel_event"),
    "calendar_list_events": ("list_events_outlook", "outlook_calendar_list_events"),
    # Tasks: Google Tasks -> Microsoft To Do.
    "tasks_create_task": ("create_task_todo", "microsoft_todo_create_task"),
    "tasks_list_tasks": ("list_tasks_todo", "microsoft_todo_list_tasks"),
    "tasks_complete_task": ("complete_task_todo", "microsoft_todo_complete_task"),
    "tasks_update_task": ("update_task_todo", "microsoft_todo_update_task"),
    "tasks_delete_task": ("delete_task_todo", "microsoft_todo_delete_task"),
    # Contacts: Google Contacts -> Outlook Contacts.
    "contacts_create_contact": ("create_contact_outlook", "outlook_contacts_create_contact"),
    "contacts_search_contacts": ("search_contacts_outlook", "outlook_contacts_search_contacts"),
    "contacts_list_contacts": ("list_contacts_outlook", "outlook_contacts_list_contacts"),
}

for _s in list(_SCHEMAS):
    _twin = _MS_TWINS.get(_s.tool)
    if _twin:
        _SCHEMAS.append(_replace(_s, intent=_twin[0], tool=_twin[1]))

_BY_INTENT = {s.intent: s for s in _SCHEMAS}
# First schema wins per tool: several intents can share one tool (a reminder is a
# calendar event), and the first listed is that tool's default reading.
_BY_TOOL: dict[str, IntentSchema] = {}
for _s in _SCHEMAS:
    _BY_TOOL.setdefault(_s.tool, _s)


def for_tool(tool_name: str) -> IntentSchema | None:
    return _BY_TOOL.get(tool_name)


def for_intent(intent_name: str) -> IntentSchema | None:
    return _BY_INTENT.get(intent_name)


def resolve(name: str) -> IntentSchema | None:
    """Look up by intent name first, then by tool name.

    Intent routing yields tool names for most requests but an intent name where
    two intents share a tool (``create_reminder`` vs ``create_calendar_event``).
    """
    return _BY_INTENT.get(name) or _BY_TOOL.get(name)
