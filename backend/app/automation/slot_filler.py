"""Natural-language slot extraction for the requirement-collection flow.

Given a user message, this module pulls out *every* field it can recognise —
dates, times, durations, an event title, email addresses — and returns them in a
normalised shape (ISO dates, ``HH:MM`` times, duration in minutes). It is the
deterministic, dependency-free core: it works without any LLM so the flow (and
its tests) are reproducible. When a Gemini key is configured, the collect
service layers the LLM's richer extraction on top (see ``llm_extractor``).

Design notes:
- Functions never raise on bad input; they return ``None``/``{}`` so the caller
  can simply skip a field it could not parse.
- Extraction is *contextual*: a bare time like "5pm" becomes the **end** time
  when a start time is already known, and the full message becomes the title
  only when we are actually asking for the title. This is what lets a reply such
  as "tomorrow evening at 4 pm" fill both the date and the start time at once
  without re-asking for the date.
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

# --- date vocabulary -------------------------------------------------------

_WEEKDAYS = {
    "monday": 0, "mon": 0, "tuesday": 1, "tue": 1, "tues": 1, "wednesday": 2,
    "wed": 2, "thursday": 3, "thu": 3, "thurs": 3, "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5, "sunday": 6, "sun": 6,
}
_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "oct": 10,
    "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}

_PERIOD_WORDS = ("morning", "afternoon", "evening", "night", "tonight", "noon", "midnight")


def _today(now: datetime | None) -> date:
    return (now or datetime.now()).date()


def resolve_date(text, now: datetime | None = None) -> str | None:
    """Resolve a free-text date to ``YYYY-MM-DD`` (or return None)."""
    if not text:
        return None
    s = str(text).strip().lower()
    today = _today(now)

    # Already ISO (possibly with a time component) — keep the date part.
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", s)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"

    # Relative keywords searched within the text (most specific first).
    if re.search(r"\bday after tomorrow\b", s) or re.search(r"\bovermorrow\b", s):
        return (today + timedelta(days=2)).isoformat()
    if re.search(r"\b(tomorrow|tmrw|tmw|tomorow|tomm)\b", s):
        return (today + timedelta(days=1)).isoformat()
    if re.search(r"\byesterday\b", s):
        return (today - timedelta(days=1)).isoformat()

    m = re.search(r"\bin\s+(\d+)\s+days?\b", s)
    if m:
        return (today + timedelta(days=int(m.group(1)))).isoformat()

    if re.search(r"\bnext week\b", s):
        return (today + timedelta(days=7)).isoformat()

    if re.search(r"\b(today|tonight)\b", s):
        return today.isoformat()

    # Weekday name, optionally prefixed with this/next/coming.
    for word, wd in _WEEKDAYS.items():
        if re.search(rf"\b{word}\b", s):
            ahead = (wd - today.weekday()) % 7
            if ahead == 0 or "next" in s:
                ahead = ahead or 7
                if "next" in s and (wd - today.weekday()) % 7 == 0:
                    ahead = 7
            return (today + timedelta(days=ahead)).isoformat()

    # "25 June" / "June 25" / "25th of June" / "Jun 25 2026"
    iso = _parse_explicit_date(s, today)
    if iso:
        return iso

    # Numeric d/m or d/m/y (assume day-first; fall back to month-first if invalid).
    m = re.search(r"\b(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?\b", s)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        year = _norm_year(m.group(3), today)
        for day_, mon_ in ((a, b), (b, a)):
            try:
                return date(year, mon_, day_).isoformat()
            except ValueError:
                continue
    return None


def _norm_year(raw, today: date) -> int:
    if not raw:
        return today.year
    y = int(raw)
    return 2000 + y if y < 100 else y


def _parse_explicit_date(s: str, today: date) -> str | None:
    month_alt = "|".join(sorted(_MONTHS, key=len, reverse=True))
    # "June 25", "Jun 25th 2026"
    m = re.search(rf"\b({month_alt})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s*(\d{{4}}))?\b", s)
    if not m:
        # "25 June", "25th of June 2026"
        m = re.search(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({month_alt})\.?(?:,?\s*(\d{{4}}))?\b", s)
        if not m:
            return None
        day_, mon_, year_ = int(m.group(1)), _MONTHS[m.group(2)], m.group(3)
    else:
        mon_, day_, year_ = _MONTHS[m.group(1)], int(m.group(2)), m.group(3)
    try:
        d = date(_norm_year(year_, today), mon_, day_)
    except ValueError:
        return None
    # A month/day already past this year most likely means next year.
    if year_ is None and d < today:
        try:
            d = d.replace(year=d.year + 1)
        except ValueError:
            pass
    return d.isoformat()


# --- time ------------------------------------------------------------------

_TIME_RE = re.compile(
    r"(?<![\d:])(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)"  # 4pm, 4:30 pm
    r"|(?<![\d:/])([01]?\d|2[0-3]):([0-5]\d)(?![\d/])",        # 16:00 (24h)
    re.I,
)


def _period_for(text: str, at: int) -> str | None:
    """Look just before a bare hour for a word that implies am/pm."""
    pre = text[max(0, at - 24):at].lower()
    if "morning" in pre:
        return "am"
    if any(w in pre for w in ("evening", "afternoon", "night", "tonight")):
        return "pm"
    return None


def find_times(text: str) -> list[str]:
    """Return all clock times in the text, in order, as ``HH:MM`` strings."""
    if not text:
        return []
    out: list[tuple[int, str]] = []
    low = text.lower()
    for word, hh in (("noon", 12), ("midnight", 0)):
        for m in re.finditer(rf"\b{word}\b", low):
            out.append((m.start(), f"{hh:02d}:00"))
    for m in _TIME_RE.finditer(text):
        if m.group(1) is not None:  # 12-hour with am/pm
            hour = int(m.group(1)) % 12
            if m.group(3).lower().startswith("p"):
                hour += 12
            minute = int(m.group(2) or 0)
        else:  # explicit 24h HH:MM
            hour, minute = int(m.group(4)), int(m.group(5))
        if hour > 23 or minute > 59:
            continue
        out.append((m.start(), f"{hour:02d}:{minute:02d}"))
    # Bare hours qualified by a period word, e.g. "evening at 4" -> 16:00.
    for m in re.finditer(r"\bat\s+(\d{1,2})\b(?!\s*:)(?!\s*(?:a\.?m|p\.?m))", low):
        hour = int(m.group(1))
        if hour > 23:
            continue
        period = _period_for(low, m.start())
        if period == "pm" and hour < 12:
            hour += 12
        elif period == "am" and hour == 12:
            hour = 0
        if period or hour:
            out.append((m.start(), f"{hour % 24:02d}:00"))
    # De-duplicate by position, keep order of appearance.
    out.sort(key=lambda p: p[0])
    seen_pos: set[int] = set()
    times: list[str] = []
    for pos, val in out:
        if pos in seen_pos:
            continue
        seen_pos.add(pos)
        times.append(val)
    return times


def parse_time(text: str) -> str | None:
    times = find_times(text)
    return times[0] if times else None


# --- duration --------------------------------------------------------------

def parse_duration(text: str) -> int | None:
    """Return a duration in minutes, or None."""
    if not text:
        return None
    s = str(text).lower()
    if re.search(r"\bhalf[ -]an?[ -]hour\b|\bhalf[ -]hour\b", s):
        return 30
    if re.search(r"\ban?\s+hour\b", s) and not re.search(r"\d", s):
        return 60
    total = 0
    found = False
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|m)\b", s):
        qty, unit = float(m.group(1)), m.group(2)
        if unit.startswith(("h",)):
            total += qty * 60
            found = True
        elif unit.startswith(("m",)):
            total += qty
            found = True
    if found:
        return int(round(total)) or None
    # "1.5 hours" handled above; bare "for 2" is ambiguous -> ignore.
    return None


# --- emails / title --------------------------------------------------------

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def find_emails(text: str) -> list[str]:
    return _EMAIL_RE.findall(text or "")


# "no", "that's everyone", "bob@x.com and that's all" — the ways a user closes an
# optional "anyone else?" round.
_DECLINE = re.compile(
    r"^(?:no|nope|nah|none|no\s?one|nobody|nothing|no more|not really|"
    r"no thanks?|no thank you|skip(?: it)?|done|finished?|"
    r"that'?s (?:all|it|everyone|enough)|that is all|just me|only me|"
    r"go ahead|proceed|book it|create it|all set)"
    r"(?:\s+else)?[\s.!,]*$",
    re.I,
)
_CONJUNCTIONS = re.compile(r"\b(?:and|also|plus|add|invite)\b", re.I)


def is_decline(message: str) -> bool:
    """True when the message declines to add anything more.

    Any addresses it carries are extracted separately, so they are stripped out
    first: "bob@x.com and that's all" both invites Bob and closes the round.
    """
    text = _CONJUNCTIONS.sub(" ", _EMAIL_RE.sub(" ", message or ""))
    return bool(_DECLINE.match(text.strip()))


# Phrases that begin a date/time/duration/attendee clause; the title ends here.
_CLAUSE_START = re.compile(
    r"\b(?:on|at|from|for|with|to|till|until|by|next|this|coming|today|tonight|tomorrow|"
    r"tmrw|yesterday|noon|midnight|morning|afternoon|evening|night|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
    r"mon|tue|tues|wed|thu|thurs|fri|sat|sun|"
    r"jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec|"
    r"january|february|march|april|june|july|august|september|october|november|december)\b",
    re.I,
)
_TIME_OR_NUM = re.compile(r"\b\d", re.I)

# Leading "please create a calendar event called …" boilerplate.
_LEAD_RE = re.compile(
    r"^\s*(?:please\s+|kindly\s+|can\s+you\s+|could\s+you\s+|i\s+(?:need|want|would\s+like|'?d\s+like)\s+(?:you\s+)?to\s+)?"
    r"(?:please\s+)?"
    r"(?:set\s*up|schedule|create|add|make|book|plan|arrange|put|setup|new|organi[sz]e)\s+"
    r"(?:an?\s+|the\s+|another\s+|new\s+)*"
    r"(?:google\s+)?(?:calendar\s+)?",
    re.I,
)
_TRAILING_MARKER = re.compile(r"\b(?:called|titled|named|entitled|about|regarding|re|subject)\b[:\s]*", re.I)
_OBJECT_NOUNS = {"event", "meeting", "appointment", "call", "reminder", "events", "meetings", ""}


def _clean_title(raw: str) -> str | None:
    t = re.sub(r"^[\s:,;.\-\"']+|[\s:,;.\-\"']+$", "", raw or "")
    # Drop a leading object noun + article ("event called" already removed).
    t = re.sub(r"^(?:an?\s+|the\s+)?(?:calendar\s+)?(?:event|meeting|appointment|call|reminder)\s+", "", t, flags=re.I)
    t = re.sub(r"^[\s:,;.\-\"']+", "", t)
    if not t or t.lower() in _OBJECT_NOUNS:
        return None
    return t[0].upper() + t[1:]


def extract_title(message: str, asking_title: bool) -> str | None:
    """Best-effort event title from a sentence.

    Priority: an explicit "called/titled/about" marker, then (when we are
    actually asking for the title) the whole message minus any time clause,
    then a heuristic strip of the leading "create a calendar event" boilerplate.
    """
    if not message:
        return None
    # 1. Explicit marker wins.
    m = _TRAILING_MARKER.search(message)
    if m:
        rest = message[m.end():]
        clause = _CLAUSE_START.search(rest)
        end = clause.start() if clause else len(rest)
        cand = _clean_title(rest[:end])
        if cand:
            return cand

    # Cut the message at the first date/time clause.
    clause = _CLAUSE_START.search(message)
    cut = clause.start() if clause else len(message)
    head = message[:cut]

    if asking_title:
        # The reply is the title; just strip any polite lead-in.
        stripped = _LEAD_RE.sub("", head, count=1)
        return _clean_title(stripped) or _clean_title(head)

    # First message with no marker: strip the "create an event" lead-in.
    stripped = _LEAD_RE.sub("", head, count=1)
    if stripped != head:
        return _clean_title(stripped)
    return None


# --- the calendar / meet extractor ----------------------------------------

def extract_calendar(message: str, collected: dict, asked: list[str], now: datetime | None) -> dict:
    """Pull title/date/start/end/duration/attendees/location from one message."""
    asked = asked or []
    collected = collected or {}
    out: dict = {}

    # Title — only treat the whole reply as a title when we asked for one.
    asking_title = "title" in asked
    title = extract_title(message, asking_title)
    if title and not collected.get("title"):
        out["title"] = title

    # Date.
    iso_date = resolve_date(message, now)
    if iso_date and not collected.get("startDate"):
        out["startDate"] = iso_date

    # Times. Two times in one message => a start..end range. A single time is the
    # start time when we don't yet have one, otherwise it's the end time — this is
    # what lets "5 pm" answer the end-time question without touching the date.
    times = find_times(message)
    range_marker = re.search(r"\b(to|till|until|-|–|through|thru)\b", message, re.I)
    have_start = bool(collected.get("startTime"))

    if len(times) >= 2:
        if not have_start:
            out["startTime"] = times[0]
        if not collected.get("endTime"):
            out["endTime"] = times[1]
    elif len(times) == 1:
        if not have_start:
            out["startTime"] = times[0]
        elif not collected.get("endTime"):
            out["endTime"] = times[0]

    # Duration.
    minutes = parse_duration(message)
    if minutes and not collected.get("duration"):
        out["duration"] = minutes

    # Attendees (emails only — a bare name can't be invited).
    emails = find_emails(message)
    if emails:
        existing = list(collected.get("attendees") or [])
        merged = existing + [e for e in emails if e not in existing]
        out["attendees"] = merged

    # An explicit second/end date ("...to next monday").
    if range_marker and out.get("endTime") is None:
        tail = message[range_marker.end():]
        end_date = resolve_date(tail, now)
        if end_date and end_date != out.get("startDate") and end_date != collected.get("startDate"):
            out["endDate"] = end_date

    return out


# --- cancel-event extractor -------------------------------------------------

_CANCEL_LEAD = re.compile(
    r"^\s*(?:please\s+|can\s+you\s+|could\s+you\s+)?"
    r"(?:cancel|delete|remove|drop)\s+"
    r"(?:one of\s+)?(?:the\s+)?(?:my\s+)?(?:a\s+)?"
    r"(?:google\s+)?(?:calendar\s+)?"
    r"(?:meeting|event|appointment|call)s?\s*",
    re.I,
)
_CANCEL_WHICH_IS = re.compile(r"\bwhich is\s+(.+?)(?:\?|$)", re.I)

# A leading command + article, for messages where the event name sits between
# the verb and the noun ("move my Budget review meeting", "cancel the standup").
# Unlike _CANCEL_LEAD/_UPDATE_LEAD it does NOT require a calendar noun, so the
# words "move my"/"cancel the" are dropped even when the noun trails the name.
_COMMAND_LEAD = re.compile(
    r"^\s*(?:please\s+|can\s+you\s+|could\s+you\s+)?"
    r"(?:reschedule|move|rename|change|update|shift|postpone|"
    r"cancel|delete|remove|drop)\s+"
    r"(?:one of\s+)?(?:the\s+|my\s+|a\s+|an\s+|that\s+|this\s+)*",
    re.I,
)


def _event_name_from_command(message: str) -> str | None:
    """Event title for an update/cancel request: drop the leading command verb
    and article, then cut the trailing date/time clause ("to 4pm", "tomorrow"),
    leaving just the name the user typed."""
    if not message:
        return None
    stripped = _COMMAND_LEAD.sub("", message, count=1)
    clause = _CLAUSE_START.search(stripped)
    if clause:
        stripped = stripped[: clause.start()]
    return _clean_title(stripped.rstrip("?. "))


def extract_cancel_event(message: str, collected: dict, asked: list[str], now: datetime | None) -> dict:
    """Pull the event title (and optional day) from a cancel/delete request."""
    collected = collected or {}
    out: dict = {}

    if collected.get("title"):
        return out

    m = _CANCEL_WHICH_IS.search(message or "")
    if m:
        title = _clean_title(m.group(1))
        if title:
            out["title"] = title

    if not out.get("title"):
        title = extract_title(message, "title" in (asked or []))
        if title:
            out["title"] = title

    if not out.get("title"):
        # Try the strict lead (verb + noun) first, then the general command
        # stripper that also handles a name sitting before the noun.
        stripped = _CANCEL_LEAD.sub("", message or "", count=1)
        title = _clean_title(stripped.rstrip("?.")) if stripped != (message or "") else None
        if not title:
            title = _event_name_from_command(message)
        if title:
            out["title"] = title

    iso_date = resolve_date(message, now)
    if iso_date and not collected.get("startDate"):
        out["startDate"] = iso_date

    return out


# --- reminder extractor -----------------------------------------------------

# "set a reminder to …", "remind me about …", "create a reminder that …".
_REMINDER_LEAD = re.compile(
    r"^\s*(?:please\s+|kindly\s+|can\s+you\s+|could\s+you\s+|"
    r"i\s+(?:need|want|would\s+like|'?d\s+like)\s+(?:you\s+)?to\s+)?"
    r"(?:(?:set|create|add|make|put|schedule)\s+(?:up\s+)?(?:an?\s+|the\s+|another\s+|new\s+)*"
    r"reminders?(?:\s+(?:to|for|about|that|saying))?"
    r"|remind\s+me(?:\s+(?:to|about|that))?)\s*",
    re.I,
)
_REMINDER_ARTICLE = re.compile(r"^(?:the|a|an|my)\s+", re.I)


def _clean_reminder_title(raw: str) -> str | None:
    """Trim and capitalise. Unlike ``_clean_title`` this keeps a leading object
    noun, because "call mom" and "meeting notes" are the reminder itself."""
    t = re.sub(r"^[\s:,;.\-\"']+|[\s:,;.\-\"']+$", "", raw or "")
    if not t or t.lower() in _OBJECT_NOUNS:
        return None
    return t[0].upper() + t[1:]


def extract_reminder_title(message: str, asking_title: bool) -> str | None:
    """What the reminder is *about*, minus the "remind me to" lead-in.

    "set a reminder to call mom tomorrow at 4pm" -> "Call mom". When the message
    leads with the time ("remind me at 4pm to …") the head is empty and we return
    None, so the flow simply asks what the reminder is about.
    """
    if not message:
        return None
    marker = _TRAILING_MARKER.search(message)
    if marker:
        cand = _head_before_clause(message[marker.end():])
        if cand:
            return cand

    stripped = _REMINDER_LEAD.sub("", message, count=1)
    if stripped == message and not asking_title:
        return None
    return _head_before_clause(stripped)


def _head_before_clause(rest: str) -> str | None:
    """Everything up to the first date/time clause, minus a lead-in article."""
    rest = _REMINDER_ARTICLE.sub("", rest.strip(), count=1)
    clause = _CLAUSE_START.search(rest)
    return _clean_reminder_title(rest[: clause.start() if clause else len(rest)])


def extract_reminder(message: str, collected: dict, asked: list, now: datetime | None) -> dict:
    """Date/time for the reminder plus what it is about. Reminders have no invitees."""
    collected = collected or {}
    out = dict(extract_calendar(message, collected, asked, now))
    out.pop("attendees", None)
    out.pop("endDate", None)

    out.pop("title", None)
    if not collected.get("title"):
        title = extract_reminder_title(message, "title" in (asked or []))
        if title:
            out["title"] = title
    return out


_UPDATE_LEAD = re.compile(
    r"^\s*(?:please\s+|can\s+you\s+|could\s+you\s+)?"
    r"(?:reschedule|move|rename|change|update|shift|postpone)\s+"
    r"(?:the\s+)?(?:my\s+)?(?:a\s+)?"
    r"(?:google\s+)?(?:calendar\s+)?"
    r"(?:meeting|event|appointment|call)s?\s*",
    re.I,
)
_RENAME_TO = re.compile(r"\b(?:rename|call it|title)\s+(?:to\s+)?(.+?)(?:\?|$)", re.I)
_MOVE_TO = re.compile(r"\b(?:to|at)\s+(.+)$", re.I)


def extract_update_event(message: str, collected: dict, asked: list[str], now: datetime | None) -> dict:
    """Pull event title and changed fields from an update/reschedule request."""
    collected = collected or {}
    out: dict = {}

    if not collected.get("title"):
        m = _CANCEL_WHICH_IS.search(message or "")
        if m:
            title = _clean_title(m.group(1))
            if title:
                out["title"] = title
        if not out.get("title"):
            title = extract_title(message, "title" in (asked or []))
            if title:
                out["title"] = title
        if not out.get("title"):
            # Strict lead (verb + noun) when it matched; otherwise the general
            # command stripper that also handles a name before the noun
            # ("move my Budget review meeting to 4pm" -> "Budget review meeting").
            stripped = _UPDATE_LEAD.sub("", message or "", count=1)
            if stripped != (message or ""):
                move = _MOVE_TO.search(stripped)
                if move:
                    stripped = stripped[: move.start()].strip()
                title = _clean_title(stripped.rstrip("?."))
            else:
                title = _event_name_from_command(message)
            if title:
                out["title"] = title

    rename = _RENAME_TO.search(message or "")
    if rename and not collected.get("newTitle"):
        nt = _clean_title(rename.group(1))
        if nt:
            out["newTitle"] = nt

    cal = extract_calendar(message, collected, asked, now)
    for key in ("startDate", "startTime", "endTime", "duration", "location"):
        if cal.get(key) and not collected.get(key):
            out[key] = cal[key]

    return out


def extract_calendar_free(message: str, collected: dict, now: datetime | None) -> dict:
    """Pull date/time window for a free/busy check."""
    out = dict(extract_event_query(message, collected, now))
    times = find_times(message)
    if times and not collected.get("startTime"):
        out["startTime"] = times[0]
    if len(times) >= 2 and not collected.get("endTime"):
        out["endTime"] = times[1]
    minutes = parse_duration(message)
    if minutes and not collected.get("duration"):
        out["duration"] = minutes
    return out


# --- calendar list (read) extractor ---------------------------------------

def extract_event_query(message: str, collected: dict, now: datetime | None) -> dict:
    """Pull just the day + range for a "what's on my calendar" read request.

    Deliberately ignores titles/times/attendees — listing events only needs a
    window. The compile step defaults to *today* when no date is given.
    """
    collected = collected or {}
    out: dict = {}

    iso_date = resolve_date(message, now)
    if iso_date and not collected.get("startDate"):
        out["startDate"] = iso_date

    if not collected.get("range") and re.search(r"\b(this week|next week|the week|whole week|upcoming|week)\b",
                                                (message or "").lower()):
        out["range"] = "week"

    return out


# --- generic (non-calendar) extractor -------------------------------------

def extract_generic(message: str, fields: list[dict], collected: dict, asked: list[str]) -> dict:
    """Fill simple text/query/email fields.

    Emails populate the first ``email``/``email_list`` field. Otherwise, when a
    single field is being asked, the whole message becomes its value.
    """
    out: dict = {}
    collected = collected or {}
    by_name = {f["name"]: f for f in fields}

    emails = find_emails(message)
    if emails:
        for f in fields:
            if f.get("input_type") in ("email_list", "email") and not collected.get(f["name"]):
                out[f["name"]] = emails if f.get("input_type") == "email_list" else emails[0]
                break

    asked = [a for a in (asked or []) if a in by_name]
    text = message.strip()
    if len(asked) == 1:
        name = asked[0]
        f = by_name[name]
        if name in out:
            pass
        elif f.get("input_type") in ("email_list", "email"):
            if emails:
                out[name] = emails if f.get("input_type") == "email_list" else emails[0]
        else:
            out[name] = text
    return out
