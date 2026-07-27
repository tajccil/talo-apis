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

    # Bare ordinal with no month ("the 25th", "on the 3rd") -> the nearest
    # occurrence of that day-of-month (this month if it hasn't passed, else the
    # next month that has such a day). Requires the st/nd/rd/th suffix so a bare
    # number is never mistaken for a date.
    m = re.search(r"\b(?:on\s+)?(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)\b", s)
    if m:
        dom = int(m.group(1))
        if 1 <= dom <= 31:
            for offset in range(0, 13):
                y = today.year + (today.month - 1 + offset) // 12
                mth = (today.month - 1 + offset) % 12 + 1
                try:
                    cand = date(y, mth, dom)
                except ValueError:
                    continue
                if offset > 0 or cand >= today:
                    return cand.isoformat()

    # Numeric d/m or d/m/y (assume day-first; fall back to month-first if invalid).
    # Never treat a clock range as a date: "3-4" / "from 3-4" is 15:00–16:00, and
    # the "15-7" inside "7:15-7:45" must not become 15 July.
    m = re.search(r"(?<![:\d])\b(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?\b(?![:\d])", s)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        year_raw = m.group(3)
        # A dash (not slash) with no year and both parts in 1–12 is almost always
        # a bare clock window when hour_range/between_window also claims it.
        if (
            year_raw is None
            and "-" in m.group(0)
            and 1 <= a <= 12 and 1 <= b <= 12
            and (hour_range(s) or between_window(s))
        ):
            return None
        year = _norm_year(year_raw, today)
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
    # Unambiguous 24h only: zero-padded 00–09, or 13–23. Bare "7:15" / "11:30"
    # without am/pm is NOT morning — see apply_context_meridiem / hour_range.
    r"|(?<![\d:/])(0\d|1[3-9]|2[0-3]):([0-5]\d)(?![\d/])",
    re.I,
)

# Compact ranges like "7-8am", "9-10pm", "7:30-8:30am" where the FIRST token
# carries no am/pm of its own — only the suffixed end would otherwise parse and
# the leading hour would be silently dropped. The negative lookahead enforces
# that the start token is bare; the end token must carry the am/pm.
_RANGE_RE = re.compile(
    r"(?<![\d:/])(\d{1,2})(?::(\d{2}))?"          # start hour (+ optional minutes)
    r"(?!\s*(?:a\.?m\.?|p\.?m\.?))"               # ...with NO am/pm of its own
    r"\s*[-–—]\s*"                                # dash / en-dash / em-dash
    r"(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)",  # end hour WITH am/pm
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


def apply_context_meridiem(times: list[str], ref_hour: int | None) -> list[str]:
    """Bias ambiguous morning HH:MM toward the remembered event's half-day.

    When the user says "7:15-7:45" against a 6 PM event and never wrote am/pm,
    inherit PM so times become 19:15–19:45. No-op when ``ref_hour`` is None or
    morning (< 12), or when a time is already in the afternoon/evening.
    """
    if not times or ref_hour is None or ref_hour < 12:
        return times
    out: list[str] = []
    for t in times:
        try:
            h, m = t.split(":")
            hour, minute = int(h), int(m)
        except (TypeError, ValueError):
            out.append(t)
            continue
        if 1 <= hour < 12:
            hour += 12
        out.append(f"{hour:02d}:{minute:02d}")
    return out


def find_times(text: str) -> list[str]:
    """Return all clock times in the text, in order, as ``HH:MM`` strings."""
    if not text:
        return []
    out: list[tuple[int, str]] = []
    low = text.lower()
    for word, hh in (("noon", 12), ("midnight", 0)):
        for m in re.finditer(rf"\b{word}\b", low):
            out.append((m.start(), f"{hh:02d}:00"))
    # Compact "N-Mam/pm" ranges: emit BOTH ends. The start inherits the end's
    # am/pm; if that inversion puts start >= end (a cross-meridian range like
    # "11-1pm"), the start flips to the other half of the day. The end token is
    # also matched by _TIME_RE below at the same position, so the position-based
    # de-duplication keeps a single entry for it.
    for m in _RANGE_RE.finditer(text):
        s_h, s_min = int(m.group(1)), int(m.group(2) or 0)
        e_h, e_min = int(m.group(3)), int(m.group(4) or 0)
        if s_h > 12 or e_h > 12 or s_min > 59 or e_min > 59:
            continue  # not a 12-hour clock range; leave it to the other passes
        pm = m.group(5).lower().startswith("p")
        end_h = (e_h % 12) + (12 if pm else 0)
        start_h = (s_h % 12) + (12 if pm else 0)
        if start_h >= end_h:  # cross-meridian ("11-1pm") -> start is the other half
            start_h = (s_h % 12) + (0 if pm else 12)
        out.append((m.start(1), f"{start_h:02d}:{s_min:02d}"))
        out.append((m.start(3), f"{end_h:02d}:{e_min:02d}"))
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
    # "for two hours" / "for three hours" — common spoken answers mid-collection.
    _WORD_HOURS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}
    m_word = re.search(r"\b(one|two|three|four|five|six)\s+hours?\b", s)
    if m_word:
        return _WORD_HOURS[m_word.group(1)] * 60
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


# Words that are never a person's name, even capitalised at a sentence start or
# as a command verb — so proper-noun extraction skips them.
_NON_NAME_WORDS = frozenset({
    "i", "is", "are", "am", "was", "were", "the", "a", "an", "do", "does", "did",
    "can", "could", "would", "will", "please", "find", "search", "show", "get",
    "give", "tell", "let", "look", "update", "change", "edit", "set", "delete",
    "remove", "drop", "add", "create", "invite", "include", "send", "who", "whose",
    "what", "whats", "which", "there", "any", "with", "for", "of", "to", "in",
    "into", "on", "at", "my", "your", "his", "her", "their", "me", "him", "them",
    "contact", "contacts", "email", "emails", "e-mail", "mail", "mails", "number",
    "numbers", "phone", "mobile", "cell", "details", "detail", "address",
    "google", "microsoft", "outlook", "gmail", "up", "and", "or", "that", "this",
    "it", "hey", "hi", "hello", "ok", "okay", "yes", "no",
    "list", "lists", "lookup", "looking", "details", "detail", "have", "has",
    "had", "got", "want", "wants", "need", "needs", "new", "save", "know", "see",
    "view", "whom", "about", "all", "some", "many", "how", "here", "want",
    # Field / quantity modifiers — never contact names ("both mobile… of pooja").
    "both", "each", "along", "including", "also", "plus", "id", "unread", "read",
    "yesterday", "today", "tonight", "pending", "draft", "drafts", "starred",
    "important", "inbox", "day", "before", "not", "seen", "unseen",
})
_PHONE_RE = re.compile(r"\+?\d[\d\s\-().]{5,}\d")
_PROPER_NOUN_RE = re.compile(r"\b[A-Z][A-Za-z'’.\-]+(?:\s+[A-Z][A-Za-z'’.\-]+){0,2}\b")


def _strip_possessive(text: str) -> str:
    return re.sub(r"[’']s$", "", (text or "").strip()).strip()


def extract_person_query(message: str, *, prefer_name: bool = False) -> str:
    """The entity to search a person by, extracted from a full sentence — an
    email, a phone number, or a proper-noun NAME — with conversational filler
    ignored. "is there any contact with the Rizwan" -> "Rizwan", "find John's
    contact" -> "John", "look up 98765 43210" -> "98765 43210". Never returns the
    whole sentence; empty when no plausible entity is present. Shared by contact
    search and (as a fallback) attendee resolution so entity extraction lives in
    one place.

    ``prefer_name=True`` skips email/phone-first matching so a write like
    "add a mobile number to Rizwan 8885851826" resolves the *contact* (Rizwan),
    not the new phone value.
    """
    text = (message or "").strip()
    if not text:
        return ""
    if prefer_name:
        # Strip emails/phones so residual name tokens win for update targets.
        text = _PHONE_RE.sub(" ", text)
        for em in find_emails(text):
            text = text.replace(em, " ")
        text = re.sub(r"\s+", " ", text).strip()
    else:
        emails = find_emails(text)
        if emails:
            return emails[0]
        pm = _PHONE_RE.search(text)
        if pm and sum(ch.isdigit() for ch in pm.group()) >= 6:
            return pm.group().strip(" ,.!?")
    # A capitalised proper-noun run (minus common non-name words) is the name.
    for m in _PROPER_NOUN_RE.finditer(text):
        words = [w for w in m.group().split()
                 if _strip_possessive(w).lower().strip(".") not in _NON_NAME_WORDS]
        if words:
            return _strip_possessive(" ".join(words))
    # Fallback (all-lowercase input): drop filler, keep the residual name tokens.
    kept = [_strip_possessive(t.strip(".,!?"))
            for t in re.split(r"\s+", text)
            if _strip_possessive(t.strip(".,!?")).lower() not in _NON_NAME_WORDS
            and t.strip(".,!?")
            and not t.strip(".,!?").isdigit()]
    return " ".join(w for w in kept if w).strip(" ,.!?")


# A whole-string check: is this value ITSELF a single email address? Unlike
# ``find_emails`` (which scans for substrings), this anchors both ends so a bare
# name like "harish" or "Taj Shaik" returns False. Used to gate attendee values
# before a calendar write — a non-email must be resolved to an address or asked
# for, never handed to the provider (which rejects it as an invalid attendee).
_STRICT_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def is_email(value: str) -> bool:
    return bool(_STRICT_EMAIL_RE.match((value or "").strip()))


# "no", "that's everyone", "bob@x.com and that's all" — the ways a user closes an
# optional "anyone else?" round.
_DECLINE = re.compile(
    r"^(?:no|nope|nah|none|no\s?one|nobody|nothing|no more|not really|"
    r"no thanks?|no thank you|skip(?: it)?|done|finished?|"
    r"don'?t\s+invite(?:\s+anyone)?|do\s+not\s+invite|skip\s+attendees?|"
    r"no\s+attendees?|without\s+(?:attendees?|guests?|invitees?)|"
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


# --- affirmation detection --------------------------------------------------
# Greenlighting a pending confirm prompt is rarely a single tidy word — people
# type "is correct please go for it", "yes correct go for it", "that's him, go
# ahead". Rather than enumerate every phrasing, we accept a reply as an
# affirmation when it is built ENTIRELY from affirmation + filler words AND
# carries at least one strong "yes" cue AND no contradicting content (a new
# time/date, an email, or a negation). That last guard is what keeps "yes, but
# move it to 5pm" or "correct the meeting time" from being read as a bare yes.

# Strong single-word cues — at least one must be present.
_AFFIRM_STRONG = frozenset({
    "yes", "yeah", "yep", "yup", "ya", "yah", "aye", "yup", "yess",
    "correct", "right", "sure", "ok", "okay", "okey", "kk",
    "confirm", "confirmed", "proceed", "continue",
    "absolutely", "definitely", "certainly", "perfect", "indeed", "affirmative",
})
# Multi-word cues (checked as substrings) that also count as a strong yes.
_AFFIRM_PHRASE_CUES = (
    "go ahead", "go for it", "do it", "add it", "sounds good", "please do", "that works",
    "works for me", "carry on", "go on", "of course", "looks good", "that is correct",
    "thats correct", "make it so",
)
# Negations — any of these means it is NOT an affirmation, tested first.
_AFFIRM_NEG = frozenset({
    "no", "nope", "nah", "not", "dont", "never", "cancel", "stop", "wrong",
    "wait", "hold", "nvm", "cant", "cannot", "neither",
})
# Filler words allowed to sit alongside the cues without disqualifying the reply.
_AFFIRM_FILLER = frozenset({
    "is", "that", "thats", "it", "this", "one", "the", "please", "go", "ahead",
    "for", "do", "add", "on", "carry", "continue", "sounds", "good", "looks", "works",
    "of", "course", "great", "cool", "fine", "a", "an", "i", "am", "and", "to",
    "with", "him", "her", "them", "so", "you", "can", "will", "lets", "let",
    "us", "me", "just", "totally", "all", "set", "yes", "correct",
}) | _AFFIRM_STRONG


def is_affirmation(message: str) -> bool:
    """True when a short reply affirms/greenlights a pending confirm prompt —
    "yes", "go ahead", "do it", "is correct please go for it", "that's him, go
    ahead". Returns False when the reply carries real content (a number/time, an
    email) or any negation, so "yes but at 5pm" and "no that's wrong" fall
    through to normal handling instead of silently confirming."""
    raw = (message or "").strip().lower().replace("'", "")
    if not raw:
        return False
    if "@" in raw or any(ch.isdigit() for ch in raw):
        return False
    tokens = re.findall(r"[a-z]+", raw)
    if not tokens:
        return False
    if any(t in _AFFIRM_NEG for t in tokens):
        return False
    has_strong = any(t in _AFFIRM_STRONG for t in tokens) or any(p in raw for p in _AFFIRM_PHRASE_CUES)
    if not has_strong:
        return False
    # Every token must be a cue or an allowed filler — a stray content word
    # ("correct the meeting time") disqualifies it as a bare affirmation.
    return all(t in _AFFIRM_FILLER for t in tokens)


# "invite Taj", "book a meeting with Taj Shaik", "add Bob" -- a bare NAME (no
# @) named as an attendee, captured only after one of these cue words so a
# capitalized word elsewhere in the sentence isn't mistaken for a name.
# The cue word is case-insensitive (a sentence-initial "Add Rizwan…" must match
# as well as "add"), but the captured NAME stays case-sensitive ([A-Z]…) so a
# lowercase filler word is never mistaken for a person.
_ATTENDEE_NAME_RE = re.compile(
    r"\b(?i:invite|invited|add|include|with)\s+([A-Z][A-Za-z.'\-]*(?:\s+[A-Z][A-Za-z.'\-]*){0,3})",
)


def extract_attendee_name_hint(message: str, asked: list[str] | None = None) -> str | None:
    """A bare attendee NAME mentioned in ``message`` -- either after an
    invite-cue word ("invite Taj Shaik", "with Bob"), or, when the attendees
    question was just asked, the whole reply itself ("Taj"). ``None`` when
    the message already carries a real email address (``find_emails`` handles
    that case) or is a decline ("no", "that's everyone") -- there's no name to
    resolve in either case.
    """
    if find_emails(message):
        return None
    text = (message or "").strip()
    if not text:
        return None
    m = _ATTENDEE_NAME_RE.search(message)
    if m:
        words = m.group(1).split()
        # The greedy capitalized run can pick up a following clause-start word
        # that also happens to be capitalized ("with Taj Tomorrow at 4pm") --
        # trim those off the end rather than treating them as part of the name.
        while words and _CLAUSE_START.match(words[-1]):
            words.pop()
        hint = " ".join(words).strip()
        return hint or None
    if asked and "attendees" in asked and not is_decline(text):
        # A whole-reply attendee answer, but never a filler word ("okay", "hmm")
        # -- those must not become a name to resolve.
        return None if is_filler(text) else text
    return None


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
_OBJECT_NOUNS = {"event", "meeting", "appointment", "call", "reminder", "events", "meetings",
                 "calendar", "calendars", ""}

# Conversational filler that carries no entity meaning -- it must never become a
# title, attendee name, or location. Rejected as a whole value ("okay" -> None)
# and stripped when it only LEADS a phrase ("please review Q3" -> "Review Q3");
# never removed mid-value, so "please review Q3" keeps "review Q3" intact.
_FILLER = {
    "okay", "ok", "okey", "kk", "yeah", "yep", "yup", "yes", "no", "nope", "nah",
    "please", "kindly", "thanks", "thank", "ty", "try", "sorry", "actually",
    "hey", "hi", "hello", "yo", "well", "hmm", "hm", "umm", "um", "uh", "er", "eh",
    "so", "just", "like", "right", "sure", "cool", "great", "oh", "ah", "lol",
}


def _filler_tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", (text or "").lower())


def is_filler(text: str) -> bool:
    """True when every word in ``text`` is conversational filler, so it must not
    be captured as an entity value (title/attendee/location)."""
    toks = _filler_tokens(text)
    return bool(toks) and all(t in _FILLER for t in toks)


def strip_leading_filler(text: str) -> str:
    """Drop a run of filler words from the START only, preserving the remainder
    ("please review Q3" -> "review Q3"). Leaves non-leading filler untouched."""
    words = (text or "").split()
    i = 0
    while i < len(words) and words[i].strip(",.!?;:'\"").lower() in _FILLER:
        i += 1
    return " ".join(words[i:])


def _clean_title(raw: str) -> str | None:
    t = re.sub(r"^[\s:,;.\-\"']+|[\s:,;.\-\"']+$", "", raw or "")
    # Drop a leading object noun + article ("event called" already removed).
    t = re.sub(r"^(?:an?\s+|the\s+)?(?:calendar\s+)?(?:event|meeting|appointment|call|reminder)\s+", "", t, flags=re.I)
    t = re.sub(r"^[\s:,;.\-\"']+", "", t)
    # Drop leading conversational filler ("please review Q3" -> "review Q3").
    t = strip_leading_filler(t)
    # Drop a trailing generic "event" wrapper ("gym event" -> "Gym"), but keep
    # meaningful type words ("client meeting"/"sales call" stay intact).
    trimmed = re.sub(r"\s+(?:calendar\s+)?events?$", "", t, flags=re.I)
    if trimmed and trimmed.lower() not in _OBJECT_NOUNS:
        t = trimmed
    if not t or t.lower() in _OBJECT_NOUNS or is_filler(t):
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


# --- dynamic activity titles ------------------------------------------------

# Small words that stay lower-case inside a title (never the first word).
_TITLE_MINOR = {"on", "to", "the", "a", "an", "of", "and", "for", "in", "at", "with"}

# Planning lead-ins that carry no meaning for the title: "I want to go swimming"
# -> "Swimming". Strips the intention verb and a leading "go (to the)".
# Contractions ("I'm", "I'd") are normalised to "I am"/"I would" first.
_ACTIVITY_LEAD = re.compile(
    r"^\s*(?:please\s+|kindly\s+|so\s+|well\s+)?"
    r"(?:i\s+(?:want|wanna|need|would\s+like|would\s+love|plan|am\s+planning|"
    r"intend|hope|wish|fancy|am\s+thinking|am\s+going|am\s+hoping)\s+(?:of\s+|to\s+)?)?"
    r"(?:go(?:ing)?\s+(?:to\s+the\s+|to\s+|for\s+(?:a\s+|my\s+)?)?)?",
    re.I,
)
# The intention phrase, wherever it sits — used to rescue the activity when a
# recurrence/date clause leads ("Every weekday I want to study" -> "Study").
_EMBEDDED_INTENT = re.compile(
    r"\bi\s+(?:am\s+|would\s+)?(?:want|wanna|need|like|love|plan|planning|"
    r"intend|hope|wish|fancy|thinking|going)\b",
    re.I,
)


def _normalise_intent_contractions(message: str) -> str:
    m = re.sub(r"^(\s*)i'?m\b", r"\1I am", message, count=1, flags=re.I)
    m = re.sub(r"^(\s*)i'?d\b", r"\1I would", m, count=1, flags=re.I)
    return m

# Where an activity title ends: a recurrence or date/time clause. Time cuts are
# OUTSIDE the trailing ``\b`` group so glued am/pm ("at 3pm") still matches.
# Bare ``\bat\b`` cuts dangling "Appointment for Me at" before noon/tomorrow.
_ACTIVITY_CUT = re.compile(
    r"\b(?:every|each|daily|weekly|monthly|fortnightly|fortnight|annually|once\s+a|"
    r"tomorrow|today|tonight|yesterday|next|this\s+(?:week|month|morning|afternoon|evening)|coming|"
    r"on\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
    r"mondays?|tuesdays?|wednesdays?|thursdays?|fridays?|saturdays?|sundays?|"
    r"morning|afternoon|evening|night|noon|midnight)\b"
    r"|\bat\s+\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)?"
    r"|\bfrom\s+\d{1,2}"
    r"|\bby\s+\d{1,2}"
    r"|\bin\s+\d{1,2}"
    r"|\bat\b",
    re.I,
)
_BENEFICIARY_RE = re.compile(
    r"\bfor\s+(?:me|us|myself|yourself|himself|herself)\b",
    re.I,
)


def _title_case(text: str) -> str:
    words = text.split()
    out = []
    for i, w in enumerate(words):
        low = w.lower()
        if i != 0 and low in _TITLE_MINOR:
            out.append(low)
        else:
            out.append(w[0].upper() + w[1:] if w else w)
    return " ".join(out)


def derive_activity_title(message: str) -> str | None:
    """A Title-Cased event title from the activity in a casual scheduling message.

    "I want to go swimming" -> "Swimming"; "I'm planning to visit London" ->
    "Visit London"; "I need to revise maths" -> "Revise Maths"; "go to the gym"
    -> "Gym"; "work on my startup every monday" -> "Work on Startup". Returns
    ``None`` when nothing meaningful is left (a bare time/date).
    """
    if not message:
        return None
    title = _derive_activity_once(message)
    if title:
        return title
    # "Every weekday I want to study" — the activity trails an intention phrase
    # that itself sits after a recurrence/date clause. Re-derive from the tail.
    m = _EMBEDDED_INTENT.search(_normalise_intent_contractions(message))
    if m:
        return _derive_activity_once(_normalise_intent_contractions(message)[m.start():])
    return None


def _derive_activity_once(message: str) -> str | None:
    stripped = _ACTIVITY_LEAD.sub("", _normalise_intent_contractions(message.strip()), count=1)
    # Also strip explicit "add/create a calendar event" boilerplate, so a message
    # that only says that (no real activity) yields no title and we ask instead.
    stripped = _LEAD_RE.sub("", stripped, count=1)
    cut = _ACTIVITY_CUT.search(stripped)
    if cut:
        stripped = stripped[: cut.start()]
    # Never bake a raw email address into a title ("meeting with alice@x.com").
    # Drop any addresses, then a now-dangling trailing preposition, so the phrase
    # collapses to the activity ("meeting" -> None -> attendee-based inference
    # produces "Meeting with Alice" instead).
    stripped = _EMAIL_RE.sub(" ", stripped)
    stripped = _BENEFICIARY_RE.sub(" ", stripped)
    stripped = re.sub(r"\s+(?:with|for|to|and|at|,)\s*$", "", stripped.strip(), flags=re.I)
    # Drop a leading possessive ("my startup" -> "startup") and tidy punctuation.
    stripped = re.sub(r"\bmy\s+", " ", stripped, flags=re.I)
    stripped = re.sub(r"\s+", " ", stripped)
    stripped = re.sub(r"^[\s:,;.\-\"']+|[\s:,;.\-\"']+$", "", stripped)
    # Drop a trailing generic "event" wrapper ("gym event" -> "gym").
    trimmed = re.sub(r"\s+(?:calendar\s+)?events?$", "", stripped, flags=re.I).strip()
    if trimmed and trimmed.lower() not in _OBJECT_NOUNS:
        stripped = trimmed
    low = stripped.lower()
    if not stripped or low in _OBJECT_NOUNS:
        # The user named a generic occasion on purpose ("schedule an appointment
        # for me at noon") — keep it as the title instead of asking again.
        if low in {"appointment", "reminder", "birthday", "anniversary"}:
            return _title_case(stripped)
        return None
    # A bare verb / filler / meeting-synonym boilerplate is not an activity.
    if low in {"go", "do", "have", "some", "something", "it",
               "a calendar event", "calendar event", "an event", "a meeting",
               "meet", "sync", "catch up", "catch-up", "1:1", "one on one",
               "get together", "get-together", "hangout"}:
        return None
    return _title_case(stripped)


# --- deterministic recurrence -----------------------------------------------

_RECUR_WEEKDAYS = {
    "monday": "monday", "mon": "monday", "tuesday": "tuesday", "tue": "tuesday",
    "tues": "tuesday", "wednesday": "wednesday", "wed": "wednesday",
    "thursday": "thursday", "thu": "thursday", "thurs": "thursday",
    "friday": "friday", "fri": "friday", "saturday": "saturday", "sat": "saturday",
    "sunday": "sunday", "sun": "sunday",
}
_ORDINALS = {"first": 1, "1st": 1, "third": 3, "3rd": 3, "fourth": 4, "4th": 4,
             "fifth": 5, "5th": 5, "last": -1}
_PERIOD_DEFAULT_TIME = {
    "morning": "08:00", "afternoon": "14:00", "evening": "18:00",
    "night": "20:00", "tonight": "20:00", "noon": "12:00", "midnight": "00:00",
}


def _weekdays_in(text: str) -> list[str]:
    days: list[str] = []
    for m in re.finditer(
        r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
        r"mon|tue|tues|wed|thu|thurs|fri|sat|sun)s?\b",
        text, re.I,
    ):
        canon = _RECUR_WEEKDAYS[m.group(1).lower()]
        if canon not in days:
            days.append(canon)
    return days


def extract_recurrence(message: str) -> dict:
    """Best-effort recurrence fields from natural language.

    Returns granular ``recurrence*`` fields (matching the collect schema), or
    ``{}`` when the message implies no repetition. Handles: "every Thursday"
    (weekly + day), "every second/other Sunday" and "every fortnight" (weekly
    interval 2), "once a month"/"monthly", "every weekday", "weekends",
    "every day"/"daily", "every morning" (daily), and "every first Monday"
    (monthly, nth weekday).
    """
    low = (message or "").lower()
    has_every = bool(re.search(r"\b(every|each)\b", low))
    plural_days = bool(re.search(
        r"\b(mondays|tuesdays|wednesdays|thursdays|fridays|saturdays|sundays)\b", low))
    freq_word = bool(re.search(r"\b(daily|weekly|monthly|yearly|annually|fortnightly|fortnight)\b", low))
    group_cue = bool(re.search(r"\b(weekday|weekdays|weekend|weekends|business\s+days?)\b", low))
    once_a = re.search(r"\bonce\s+(?:a|every|per)\s+(day|week|month|year|fortnight)\b", low)
    if not (has_every or plural_days or freq_word or group_cue or once_a):
        return {}

    out: dict = {}

    # Interval: "every other/second X" and "fortnight(ly)" => 2; "every third" => 3;
    # "every N days/weeks/months" => N.
    interval = 1
    m = re.search(r"\bevery\s+(\d+)\s+(days?|weeks?|months?|years?)\b", low)
    if m:
        interval = int(m.group(1))
    elif re.search(r"\bfortnight(?:ly)?\b", low) or re.search(r"\bevery\s+(?:other|second)\b", low):
        interval = 2
    elif re.search(r"\bevery\s+third\b", low):
        interval = 3

    days = _weekdays_in(low)

    # nth weekday of the month ("first Monday", "last Friday") — NOT "second/other",
    # which we read as fortnightly above.
    setpos = None
    nth = re.search(
        r"\b(first|third|fourth|fifth|last|1st|3rd|4th|5th)\s+"
        r"(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
        low,
    )
    if nth:
        setpos = _ORDINALS[nth.group(1)]
        days = [nth.group(2)]

    # Frequency.
    freq = None
    if re.search(r"\b(daily|every\s+day|each\s+day)\b", low) or re.search(r"\bevery\s+(morning|afternoon|evening|night)\b", low) or (once_a and once_a.group(1) == "day"):
        freq = "daily"
    elif re.search(r"\b(monthly|every\s+month|each\s+month)\b", low) or (once_a and once_a.group(1) == "month"):
        freq = "monthly"
    elif re.search(r"\b(yearly|annually|every\s+year|each\s+year)\b", low) or (once_a and once_a.group(1) == "year"):
        freq = "yearly"
    elif re.search(r"\b(weekly|every\s+week|each\s+week)\b", low) or re.search(r"\bfortnight(?:ly)?\b", low) or (once_a and once_a.group(1) in ("week", "fortnight")):
        freq = "weekly"

    if setpos is not None:
        freq = "monthly"
    elif re.search(r"\b(weekday|weekdays|business\s+days?)\b", low):
        freq, days = "weekly", ["monday", "tuesday", "wednesday", "thursday", "friday"]
    elif re.search(r"\b(weekend|weekends)\b", low):
        freq, days = "weekly", ["saturday", "sunday"]

    if freq is None:
        freq = "weekly" if days else None
    if freq is None:
        return {}

    out["recurrenceFreq"] = freq
    if interval > 1:
        out["recurrenceInterval"] = interval
    if days and freq in ("weekly", "monthly"):
        out["recurrenceDaysOfWeek"] = days
    if setpos is not None:
        out["recurrenceSetpos"] = setpos
    return out


def period_default_time(message: str) -> str | None:
    """A default HH:MM for a lone part-of-day ('every morning' -> 08:00)."""
    low = (message or "").lower()
    for word, hm in _PERIOD_DEFAULT_TIME.items():
        if re.search(rf"\b{word}\b", low):
            return hm
    return None


# A birthday/anniversary is conventionally a whole-day occasion -- unlike a
# meeting or a "go swimming" activity, no one expects to be asked for a start
# time to put one on the calendar. Only applies when the message itself gives
# no explicit time (an explicit "birthday party at 6pm" still asks normally).
_ALL_DAY_OCCASION_RE = re.compile(r"\b(birthday|anniversary)\b", re.I)


# --- the calendar / meet extractor ----------------------------------------

_PEOPLE_MEETING_CUE = re.compile(
    r"\b(?:schedule|book|set\s+up|arrange|add|create|put)\s+(?:a\s+|an\s+|the\s+)?"
    r"(sync|catch[- ]?up|1:1|one[- ]on[- ]one|one-on-one)\b",
    re.I,
)
_PEOPLE_TITLE = {
    "sync": "Sync",
    "catch-up": "Catch-up",
    "catch up": "Catch-up",
    "1:1": "1:1",
    "one on one": "1:1",
    "one-on-one": "1:1",
}


def _people_meeting_cue(message: str) -> str | None:
    """Default title when the utterance schedules a bare people meeting (INC-001).

    Requires a create verb + the cue as the activity noun so "Project Sync" /
    "Daily Sync notes" do not force an attendees ask.
    """
    m = _PEOPLE_MEETING_CUE.search(message or "")
    if not m:
        return None
    return _PEOPLE_TITLE.get(m.group(1).lower(), m.group(1).title())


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
    # Casual scheduling ("I want to go swimming tomorrow") names no event
    # explicitly — derive a title from the activity itself.
    if not out.get("title") and not collected.get("title") and not asking_title:
        activity = derive_activity_title(message)
        if activity:
            out["title"] = activity

    # People-meeting cues ("schedule a sync") — even when activity title is
    # filtered as boilerplate, mark the create so clarify asks who first
    # (INC-001) and seed a short default title.
    if not collected.get("attendees") and not collected.get("attendees_skipped"):
        people = _people_meeting_cue(message)
        if people:
            out["_people_meeting"] = True
            if not out.get("title") and not collected.get("title") and not asking_title:
                out["title"] = people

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
    else:
        # No explicit-clock time — accept a bare-hour range ("gym from 8 to 9",
        # "dinner 6 to 7") using the daytime heuristic, so a natural request
        # completes instead of stalling on "what time?".
        window = hour_range(message)
        if window:
            if not have_start:
                out["startTime"] = window[0]
            if not collected.get("endTime"):
                out["endTime"] = window[1]
        else:
            # Answering "what time should it start?" with bare "11" / "11:30" /
            # "11 tomorrow" — only when that field was asked (never in free text).
            bare = contextual_bare_time(message, asked)
            if bare:
                if not have_start:
                    out["startTime"] = bare
                elif not collected.get("endTime"):
                    out["endTime"] = bare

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

    # Recurrence ("every Thursday", "once a month") — fill only what's not set.
    for key, value in extract_recurrence(message).items():
        if not collected.get(key):
            out[key] = value

    # Birthdays/anniversaries are conventionally whole-day occasions -- if no
    # explicit time was given, mark it all-day instead of asking for one or
    # guessing a time from a vague part-of-day phrase below.
    is_all_day_occasion = (
        not times and not minutes and not collected.get("allDay")
        and bool(_ALL_DAY_OCCASION_RE.search(message))
    )
    if is_all_day_occasion:
        out["allDay"] = True

    # A lone part of day ("every morning", "in the evening") with no clock time
    # implies a sensible default start time, so we don't have to ask.
    if not out.get("startTime") and not have_start and not times and not is_all_day_occasion:
        default = period_default_time(message)
        if default:
            out["startTime"] = default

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


def extract_update_event(message: str, collected: dict, asked: list[str],
                         now: datetime | None,
                         context_hour: int | None = None) -> dict:
    """Pull event title and changed fields from an update/reschedule request.

    ``context_hour`` is the remembered/live event's start hour (0–23). When the
    user omits am/pm ("7:15-7:45" against a 6 PM lunch), times inherit that
    meridiem instead of collapsing to morning.
    """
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

    # A literal address on an update ("add bob@x.com to that meeting") is an
    # attendee to ADD -- a bare name goes through the name->email confirm instead
    # (attendee_resolution), which never reaches here.
    if not collected.get("attendees"):
        emails = find_emails(message)
        if emails:
            out["attendees"] = emails

    cal = extract_calendar(message, collected, asked, now)
    # Inherit meridiem from the live/remembered event when the message has no
    # explicit am/pm (architectural: context resolution, not phrase patches).
    # Glued forms ("7:15am") have no word boundary before am — match without \b.
    if context_hour is not None and not re.search(r"a\.?m\.?|p\.?m\.?", message or "", re.I):
        for key in ("startTime", "endTime"):
            if cal.get(key):
                biased = apply_context_meridiem([cal[key]], context_hour)
                if biased:
                    cal[key] = biased[0]
    copy_keys = [
        "startTime", "endTime", "duration", "location",
        "recurrenceFreq", "recurrenceInterval", "recurrenceDaysOfWeek", "recurrenceSetpos",
    ]
    # A weekday named as part of a recurrence change ("change it to every Tuesday")
    # is the new recurring day, not a one-off date to move the event to — so don't
    # also carry a startDate parsed from that same weekday.
    if not cal.get("recurrenceDaysOfWeek"):
        copy_keys.insert(0, "startDate")
    for key in copy_keys:
        if cal.get(key) not in (None, "", [], {}) and not collected.get(key):
            out[key] = cal[key]

    return out


# "between 2 and 6" / "from 2 to 6" with BARE hours (no am/pm). These are
# genuinely ambiguous, so only the free-time extractor uses this — event
# creation keeps requiring an explicit am/pm or 24h clock.
_BETWEEN_RE = re.compile(
    r"\b(?:between|from)\s+(\d{1,2})(?::(\d{2}))?\s*"
    r"(?:and|to|until|till|through|thru|-|–|—)\s+(\d{1,2})(?::(\d{2}))?\b",
    re.I,
)


def _daytime_hour(h: int) -> int:
    """A bare hour read as a working-day time: 1-6 -> afternoon (PM), 7-11 ->
    morning (AM), 12 -> noon. So "between 2 and 6" means 14:00-18:00."""
    if h == 12:
        return 12
    return h + 12 if 1 <= h <= 6 else h


# A whole-reply (or time-first) answer to "what time?" — "11", "11:30",
# "around 11", "11 tomorrow", "11 for two hours". am/pm forms stay with
# find_times; ranges stay with hour_range. Gated on `asked` so free-text
# never misreads "11 people" as a clock time.
_BARE_TIME_ANSWER_RE = re.compile(
    r"^\s*(?:at\s+|around\s+|about\s+)?"
    r"(\d{1,2})(?::([0-5]\d))?"
    r"(?!\s*(?:a\.?m\.?|p\.?m\.?))"
    r"(?:\s+(?:tomorrow|today|tonight))?"
    r"(?:\s+for\s+.+)?"
    r"\s*$",
    re.I,
)


def contextual_bare_time(message: str, asked: list[str] | None) -> str | None:
    """HH:MM from a bare hour when the pending question is a time field."""
    asked = asked or []
    if "startTime" not in asked and "endTime" not in asked:
        return None
    m = _BARE_TIME_ANSWER_RE.match(message or "")
    if not m:
        return None
    hour, minute = int(m.group(1)), int(m.group(2) or 0)
    if hour > 23:
        return None
    if hour == 0:
        pass  # midnight
    elif hour <= 12:
        hour = _daytime_hour(hour)
    return f"{hour:02d}:{minute:02d}"


def between_window(message: str) -> tuple[str, str] | None:
    """Parse a bare-hour "between N and M" / "from N to M" window into
    ``(startTime, endTime)`` HH:MM, or ``None`` when it doesn't apply (no match,
    or a token carries am/pm — which ``find_times`` already handles)."""
    m = _BETWEEN_RE.search(message or "")
    if not m:
        return None
    if re.search(r"\d\s*(?:a\.?m|p\.?m)", message[m.start():m.end() + 3], re.I):
        return None  # explicit am/pm present — leave it to find_times
    sh, sm, eh, em = int(m.group(1)), int(m.group(2) or 0), int(m.group(3)), int(m.group(4) or 0)
    if sh > 23 or eh > 23 or sm > 59 or em > 59:
        return None
    start_h, end_h = _daytime_hour(sh), _daytime_hour(eh)
    if end_h * 60 + em <= start_h * 60 + sm:  # e.g. "2 and 10" -> 2pm..10pm
        alt = eh + 12 if eh <= 11 else eh
        if alt * 60 + em <= start_h * 60 + sm:
            return None
        end_h = alt
    if end_h > 23:
        return None
    return f"{start_h:02d}:{sm:02d}", f"{end_h:02d}:{em:02d}"


# A bare "N to M" / "N-M" hour range with NO am/pm and NO "between/from" lead —
# e.g. "8 to 9", "6-7". Both endpoints must be 1-12 to read as clock hours.
_BARE_RANGE_RE = re.compile(
    r"\b(\d{1,2})(?::(\d{2}))?\s*(?:to|until|till|through|thru|-|–|—)\s*(\d{1,2})(?::(\d{2}))?\b",
    re.I,
)
# Words right after a range that mean it was a count, not a time ("2 to 3 people",
# "3-4 weeks") — so those never get read as clock hours.
_RANGE_COUNT_STOP = re.compile(
    r"^(?:people|guests?|attendees?|persons?|folks?|of\b|weeks?|days?|months?|years?|"
    r"times?|hours?|hrs?|minutes?|mins?|km|miles?|kg|lbs?)\b",
    re.I,
)


def hour_range(message: str) -> tuple[str, str] | None:
    """A start..end clock window from a bare-hour range, applying the daytime
    heuristic ("8 to 9" -> 08:00-09:00, "6 to 7" -> 18:00-19:00). Handles both
    "between/from N to M" (via :func:`between_window`) and a bare "N to M"/"N-M".
    Returns ``None`` when there is no range, an am/pm is present (``find_times``
    owns that), an endpoint is out of 1-12, or the range is really a count."""
    window = between_window(message)
    if window:
        return window
    m = _BARE_RANGE_RE.search(message or "")
    if not m:
        return None
    if re.search(r"\d\s*(?:a\.?m|p\.?m)", message, re.I):
        return None  # explicit am/pm — find_times handles it
    sh, sm, eh, em = int(m.group(1)), int(m.group(2) or 0), int(m.group(3)), int(m.group(4) or 0)
    if not (1 <= sh <= 12 and 1 <= eh <= 12) or sm > 59 or em > 59:
        return None
    if _RANGE_COUNT_STOP.match(message[m.end():].lstrip()):
        return None
    start_h, end_h = _daytime_hour(sh), _daytime_hour(eh)
    # Compare full minutes so "7:15-7:45" stays the same half-day (hour-only
    # compare used to force the end into the opposite half).
    if end_h * 60 + em <= start_h * 60 + sm:
        alt = eh + 12 if eh <= 11 else eh
        if alt * 60 + em <= start_h * 60 + sm:
            return None
        end_h = alt
    if end_h > 23:
        return None
    return f"{start_h:02d}:{sm:02d}", f"{end_h:02d}:{em:02d}"


def extract_calendar_free(message: str, collected: dict, now: datetime | None) -> dict:
    """Pull date/time window for a free/busy check."""
    out = dict(extract_event_query(message, collected, now))
    window = between_window(message)
    if window:
        if not collected.get("startTime"):
            out["startTime"] = window[0]
        if not collected.get("endTime"):
            out["endTime"] = window[1]
    else:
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

def extract_contact_create(message: str, collected: dict, asked: list[str]) -> dict:
    """Name + phone + email from a contact-create utterance.

    "add a contact with jagan 6655443322" → given_name=jagan, phone=6655443322.
    Never treats the phone digits as the contact name.
    """
    out: dict = {}
    collected = collected or {}
    text = message or ""

    emails = find_emails(text)
    if emails and not collected.get("email"):
        out["email"] = emails[0]

    pm = _PHONE_RE.search(text)
    if pm and sum(ch.isdigit() for ch in pm.group()) >= 6 and not collected.get("phone"):
        out["phone"] = pm.group().strip(" ,.!?")

    if not collected.get("given_name"):
        name = extract_person_query(text, prefer_name=True)
        # Drop residual create-command filler that prefer_name may leave.
        if name:
            name = re.sub(
                r"^(?:contact|with|named|called)\s+", "", name, flags=re.I,
            ).strip()
        if name and not name.isdigit():
            parts = name.split()
            out["given_name"] = parts[0]
            if len(parts) > 1 and not collected.get("family_name"):
                out["family_name"] = " ".join(parts[1:])

    # Single-field answers while slot-filling.
    asked = [a for a in (asked or []) if a in ("given_name", "family_name", "phone", "email")]
    if len(asked) == 1 and asked[0] not in out and asked[0] not in collected:
        field = asked[0]
        if field == "email" and emails:
            out["email"] = emails[0]
        elif field == "phone" and pm:
            out["phone"] = pm.group().strip(" ,.!?")
        elif field in ("given_name", "family_name") and text.strip():
            out[field] = text.strip()
    return out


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
