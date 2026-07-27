"""Natural-language → Gmail search-query builder.

The automation chat lets users ask for mail in plain English ("what mails did I
get today", "unread from Amazon", "emails yesterday", "invoices", "starred").
Gmail's API expects the query in *Gmail search syntax*, so a raw sentence like
``what mails did I get today`` becomes a full-text search for those literal
words and matches nothing.

``build_gmail_query`` translates the sentence into real Gmail operators
(``after:``/``before:``, ``newer_than:``, ``from:``, ``is:unread``,
``is:starred``, ``in:drafts``, ``category:promotions``, ``has:attachment``,
...), seeds a helpful term group for action-based categories ("invoices",
"approvals pending", "meeting invitations", ...), and keeps any leftover
keywords -- so the search actually returns the right mail. If the text already
looks like Gmail syntax it is passed through unchanged.

Sender resolution ("from Taj" -> every plausible matching address, not an
exact-match single token) is layered on top via ``resolve_sender_clause``,
which is the only place this module touches a database (through
``app.services.sender_resolution_service``, imported lazily so this module
stays import-cheap for callers that never need it). ``build_gmail_query``
accepts an optional ``user`` -- callers that have one (the real, executing
turn) get full sender resolution; callers without one (e.g. the deterministic
router's first-guess suggestion, before a user/session is necessarily in
scope) still get a sensible literal ``from:"<hint>"`` clause, which Gmail's own
search already matches against display names, not just addresses.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from app.automation import slot_filler  # dependency-free (re/datetime only) — no cycle

# Month/weekday vocab for recognising a specific calendar date after "from"
# ("emails from July 10", "from Monday", "from 2026-07-10"). Reuses slot_filler's
# month table; email search reads BACKWARD in time, so these resolve to the most
# recent past occurrence (unlike slot_filler.resolve_date, which is future-first).
_MONTH_ALT = "|".join(sorted(slot_filler._MONTHS, key=len, reverse=True))
_WEEKDAY_NUM = {
    "monday": 0, "mon": 0, "tuesday": 1, "tue": 1, "tues": 1, "wednesday": 2,
    "wed": 2, "thursday": 3, "thu": 3, "thur": 3, "thurs": 3, "friday": 4,
    "fri": 4, "saturday": 5, "sat": 5, "sunday": 6, "sun": 6,
}
_MONTH_DAY_RE = re.compile(rf"\b({_MONTH_ALT})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s*(\d{{4}}))?\b", re.I)
_DAY_MONTH_RE = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_MONTH_ALT})\.?(?:,?\s*(\d{{4}}))?\b", re.I)
_ISO_DATE_RE = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
_NUMERIC_DATE_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b")
_WEEKDAY_RE = re.compile(
    r"\b(this\s+|last\s+|past\s+|previous\s+)?"
    r"(monday|mon|tuesday|tues|tue|wednesday|wed|thursday|thurs|thur|thu|friday|fri|saturday|sat|sunday|sun)\b",
    re.I,
)

# If the caller already used a Gmail operator we assume the query is real Gmail
# syntax and leave it untouched (idempotent — safe to call more than once).
_OPERATOR_RE = re.compile(
    r"\b(from|to|cc|bcc|subject|label|in|is|has|filename|after|before|"
    r"newer_than|older_than|newer|older|category|list|deliveredto|size|larger|smaller):",
    re.I,
)

# Conversational filler dropped before leftover keywords are kept.
_FILLER = {
    "what", "whats", "which", "show", "me", "my", "the", "a", "an", "any",
    "all", "do", "i", "did", "have", "has", "had", "got", "get", "getting",
    "for", "of", "was", "were", "are", "is", "there", "received", "receive",
    "read", "check", "find", "list", "see", "give", "please", "mail", "mails",
    "email", "emails", "e-mail", "e-mails", "message", "messages", "msg",
    "inbox", "about", "regarding", "on", "and", "that", "this", "to", "from",
    "you", "could", "can", "would", "some", "in", "recent", "arrived",
    "arrive", "arriving", "pending", "do", "have",
    # Conversational verbs/pronouns/recency words that a natural request carries
    # ("read the emails I got today and TELL me what is in THEM", "read Taj's
    # LATEST email and SUMMARIZE it") but which are never Gmail search content.
    "tell", "them", "they", "it", "its", "us", "we", "he", "she", "him", "her",
    "let", "know", "miss", "missed", "receiving", "gotten", "summarize",
    "summarise", "summary", "explain", "explaining", "body", "content",
    "contents", "latest", "newest", "oldest", "top", "want", "wanna", "need", "needs",
    "everything", "anything", "something", "whatever", "just", "then", "up",
    "out", "back", "again", "did", "does", "say", "says", "said", "sending",
    "sends", "send",
    # "How many unread emails?" / "count my emails" / "total unread" -- count
    # phrasing that must compile to the same clean query a plain listing
    # would ("is:unread" / "in:inbox"), never leak "how many"/"count"/"total"
    # in as literal full-text search terms.
    "count", "counting", "how", "many", "there", "total", "number",
    # Unread / recency leftovers after synonym normalisation.
    "seen", "unseen", "yet", "still", "haven", "havent", "before", "day", "not",
}

_DOW = {"monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"}

# Relative-time phrases used to recognise a bare refinement ("yesterday") that
# should continue an active email search rather than be treated as off-topic.
_TIME_CUE_RE = re.compile(
    r"\b(today|tonight|yesterday|day\s+before\s+yesterday|"
    r"this\s+week|last\s+week|past\s+week|"
    r"this\s+month|last\s+month|past\s+month|"
    r"(?:last|past|previous)\s+\d+\s+days?)\b",
    re.I,
)

# Folder/category phrases -> the Gmail operator that scopes a search to them.
# All of these run through the same generic search (`gmail_search_messages`),
# so no dedicated connector method is needed per folder -- see gmail_connector.py.
_FOLDER_OPERATORS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\bstarred\b", re.I), "is:starred"),
    # "important email(s)" / "emails marked important" — never conversational
    # opinion filler ("sound important", "are important or require a reply").
    (re.compile(
        r"\bimportant\s+(?:e-?mails?|mails?|messages?)\b"
        r"|\b(?:e-?mails?|mails?|messages?)\s+(?:that\s+are\s+|marked\s+)?important\b",
        re.I,
    ), "is:important"),
    (re.compile(r"\b(spam|junk)\b", re.I), "in:spam"),
    (re.compile(r"\b(trash|deleted|bin)\b", re.I), "in:trash"),
    # Only the SENT FOLDER ("sent email", "my sent", "emails I sent", "in sent"),
    # never a bare verb — "Gemini sent yesterday" means mail FROM Gemini, not my
    # sent box (that name is picked up as an implicit sender below).
    (re.compile(r"\bsent\s+(?:e-?mails?|messages?|items?|folder|box)\b"
                r"|\b(?:my|the|in)\s+sent\b|\b(?:e-?mails?|messages?)\s+i\s+sent\b"
                r"|\bi\s+sent\b", re.I), "in:sent"),
    (re.compile(r"\bdrafts?\b", re.I), "in:drafts"),
    (re.compile(r"\bpromotions?\b", re.I), "category:promotions"),
    (re.compile(r"\bsocial\b", re.I), "category:social"),
    (re.compile(r"\bupdates?\s+(?:category|tab|folder)\b|\bupdates\s+emails?\b", re.I), "category:updates"),
    (re.compile(r"\bforums?\b", re.I), "category:forums"),
    (re.compile(r"\bprimary\s+inbox\b", re.I), "category:primary"),
]

# Action-based / semantic email categories -> a Gmail keyword OR-group seeded
# into the search. These are literal terms (Gmail's own indexing already
# covers subject/body/attachment text reasonably well for them); true semantic
# recall ("AI model" -> a "Gemini" email) is layered on separately by the
# knowledge-base search (see knowledge_retrieval_service.py), not here.
_ACTION_CATEGORY_TERMS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\binvoices?\b", re.I), '("invoice" OR "bill")'),
    (re.compile(r"\bapprovals?\b|\bawaiting approval\b|\bpending approval\b", re.I),
     '("approval" OR "please approve" OR "awaiting your approval")'),
    (re.compile(r"\b(meeting|calendar)\s+invit\w*\b", re.I), '("invite" OR "invitation")'),
    (re.compile(r"\bresumes?\b|\bcv\b", re.I), '("resume" OR "CV" OR "curriculum vitae")'),
    (re.compile(r"\bpurchase\s+orders?\b", re.I), '("purchase order" OR "PO number")'),
    (re.compile(r"\bcontracts?\b|\bnda\b|\bagreements?\b", re.I), '("contract" OR "agreement" OR "NDA")'),
    (re.compile(r"\btravel\s+confirmations?\b", re.I),
     '("booking confirmation" OR "itinerary" OR "reservation")'),
    (re.compile(r"\botps?\b|\bone-?time\s+passwords?\b|\bverification\s+codes?\b", re.I),
     '("OTP" OR "one-time password" OR "verification code")'),
    (re.compile(r"\breceipts?\b", re.I), '("receipt")'),
    (re.compile(r"\bship(?:ping|ment)s?\b|\btracking\s+numbers?\b", re.I),
     '("shipped" OR "tracking" OR "delivery")'),
    (re.compile(r"\bjob\s+applications?\b", re.I), '("application" OR "position")'),
]

# Words that end a sender-name capture early, so "from John Smith about the
# invoice" yields "John Smith", not "John Smith about the invoice". Includes date
# words ("on July 10", "last week", month names) so a sender never swallows a
# trailing date clause ("from Taj on July 10" -> "Taj").
_SENDER_BOUNDARY_WORDS = {
    "about", "regarding", "concerning", "today", "tonight", "yesterday",
    "unread", "with", "that", "which", "and", "or", "who", "please",
    "on", "last", "past", "previous", "this", "next", "since", "before",
    "after", "during", "morning", "afternoon", "evening", "night",
    "attachment", "attachments", "attached", "starred", "important",
} | _DOW | set(slot_filler._MONTHS)


def _today(now: datetime | None) -> date:
    if isinstance(now, datetime):
        return now.date()
    if isinstance(now, date):
        return now
    return datetime.now().date()


def _gdate(d: date) -> str:
    return d.strftime("%Y/%m/%d")


def _single_day(d: date) -> str:
    """Gmail clause matching exactly one calendar day."""
    return f"after:{_gdate(d)} before:{_gdate(d + timedelta(days=1))}"


def _past_orient(d: date, today: date, had_year: bool) -> date:
    """Email dates are in the past: with no explicit year, a future date ("July
    25" when today is July 19) most likely meant last year."""
    if not had_year and d > today:
        try:
            return d.replace(year=d.year - 1)
        except ValueError:
            pass
    return d


def _extract_specific_date(text: str, today: date) -> tuple[str | None, str | None]:
    """A single calendar date named in ``text`` — a month/day ("July 10", "10
    June"), an ISO date, a numeric ``d/m`` date, or a weekday ("Monday", "last
    Friday") — as ``(gmail_clause, matched_substring)`` resolved backward in
    time, or ``(None, None)``. The matched substring lets the caller consume it
    so it isn't re-read as a sender or a leftover keyword."""
    m = _ISO_DATE_RE.search(text)
    if m:
        try:
            return _single_day(date(int(m.group(1)), int(m.group(2)), int(m.group(3)))), m.group(0)
        except ValueError:
            pass
    for rx, order in ((_MONTH_DAY_RE, "md"), (_DAY_MONTH_RE, "dm")):
        m = rx.search(text)
        if m:
            mon_name, day_str, year = (m.group(1), m.group(2), m.group(3)) if order == "md" \
                else (m.group(2), m.group(1), m.group(3))
            try:
                d = date(int(year) if year else today.year, slot_filler._MONTHS[mon_name.lower()], int(day_str))
            except (ValueError, KeyError):
                continue
            return _single_day(_past_orient(d, today, bool(year))), m.group(0)
    m = _NUMERIC_DATE_RE.search(text)
    if m:
        a, b, year = int(m.group(1)), int(m.group(2)), m.group(3)
        yr = (2000 + int(year) if int(year) < 100 else int(year)) if year else today.year
        for day_, mon_ in ((a, b), (b, a)):  # day-first, then month-first
            try:
                d = date(yr, mon_, day_)
            except ValueError:
                continue
            return _single_day(_past_orient(d, today, bool(year))), m.group(0)
    m = _WEEKDAY_RE.search(text)
    if m:
        wd = _WEEKDAY_NUM[m.group(2).lower()]
        back = (today.weekday() - wd) % 7
        # A bare weekday means the most recent PAST one; "this Monday" can be today.
        if back == 0 and not (m.group(1) or "").lower().startswith("this"):
            back = 7
        return _single_day(today - timedelta(days=back)), m.group(0)
    return None, None


def _hint_is_date(hint: str) -> bool:
    """True when a candidate sender hint is really a date/time expression ("July
    10", "Monday", "2026-07-10", "this morning") — never a person to search by."""
    t = (hint or "").strip().lower()
    if not t:
        return False
    # Relative day words ("Today's emails", "Yesterday's mail") — capitalised at a
    # sentence start, these must never be read as a person's name.
    if t in {"today", "tonight", "yesterday", "tomorrow", "now"}:
        return True
    if (_ISO_DATE_RE.search(t) or _NUMERIC_DATE_RE.search(t)
            or _MONTH_DAY_RE.search(t) or _DAY_MONTH_RE.search(t)):
        return True
    if re.fullmatch(r"(?:this\s+|last\s+|past\s+|next\s+)?"
                    r"(?:monday|mon|tuesday|tues|tue|wednesday|wed|thursday|thurs|thur|thu|"
                    r"friday|fri|saturday|sat|sunday|sun)", t):
        return True
    if t in slot_filler._MONTHS:
        return True
    if re.fullmatch(r"(?:this\s+|last\s+|yesterday\s*)?(?:morning|afternoon|evening|night|noon)", t):
        return True
    return False


def extract_sender_hint(text: str) -> str | None:
    """The (possibly multi-word) name/address after "from" -- up to 4 tokens,
    stopping at the first punctuation or topic/time word. Multi-word-aware
    (unlike a single-token regex), so "from Shaik Tajuddin" and "from John
    Smith" resolve as one phrase instead of dropping everything past the first
    word."""
    m = re.search(r"\bfrom\s+([a-z0-9._%+\-@'\s]+)", text, re.I)
    if not m:
        return None
    tail = re.split(r"[.,!?;]", m.group(1), maxsplit=1)[0]
    tokens = tail.split()
    hint_tokens: list[str] = []
    for tok in tokens[:4]:
        if tok.lower() in _SENDER_BOUNDARY_WORDS:
            break
        hint_tokens.append(tok)
    if not hint_tokens:
        return None
    hint = " ".join(hint_tokens)
    if hint.isdigit() or hint.lower() in ({"today", "yesterday", "me", "now"} | _DOW):
        return None
    # A date/time expression after "from" ("from July 10", "from Monday") is a
    # date filter, never a person — leave it for the date extractor.
    if _hint_is_date(hint):
        return None
    return hint


# Sender named WITHOUT the word "from": a possessive ("Taj's email", "Gemini's
# mail") or a send verb ("Gemini sent yesterday", "Taj emailed me"). Requires a
# capitalised name so a lowercase filler word is never taken as a person.
_POSSESSIVE_SENDER_RE = re.compile(r"\b([A-Z][A-Za-z0-9._%+\-]*)'s\b")
_VERB_SENDER_RE = re.compile(
    r"\b([A-Z][A-Za-z0-9._%+\-]*)\s+(?:sent|emailed|e-mailed|mailed|wrote|messaged)\b",
)


def extract_implicit_sender(text: str) -> tuple[str | None, str | None]:
    """A sender named without "from" — "Taj's email" / "Gemini sent yesterday" —
    as ``(name, matched_substring)``, or ``(None, None)``. Rejects a date word
    that happens to be capitalised at the start of a sentence ("Today's emails",
    "Yesterday's mail") via the same date guard the "from" path uses."""
    for rx in (_POSSESSIVE_SENDER_RE, _VERB_SENDER_RE):
        for m in rx.finditer(text or ""):
            name = m.group(1)
            if _hint_is_date(name) or name.lower() in _FILLER:
                continue
            return name, m.group(0)
    return None, None


def resolve_sender_clause(user, hint: str) -> str:
    """The Gmail ``from:`` clause for a name/address hint.

    Every plausible matching sender is OR'd together rather than collapsing to
    one (or asking which one) -- "group multiple matching senders together and
    search all of them" is the whole point. Falls back to a literal quoted
    ``from:"<hint>"`` search (Gmail's own indexing already matches this against
    a sender's display name, not just their address) when nothing in the
    user's resolved contacts matches yet -- never a hard failure.
    """
    candidates: list[dict] = []
    try:
        from app.services.sender_resolution_service import resolve_person_candidates
        candidates = resolve_person_candidates(user, hint)
    except Exception:  # noqa: BLE001 — resolution is best-effort, never blocks the search
        candidates = []
    emails: list[str] = []
    for cand in candidates:
        for email in cand.get("emails") or []:
            if email not in emails:
                emails.append(email)
    if not emails:
        return f'from:"{hint}"'
    if len(emails) == 1:
        return f"from:{emails[0]}"
    return "(" + " OR ".join(f"from:{e}" for e in emails) + ")"


def inbox_unread_query() -> str:
    """Inbox-scoped unread query — matches Gmail's inbox unread badge, not every
    unread message across all labels/folders."""
    return "in:inbox is:unread"


def is_inbox_unread_query(query: str) -> bool:
    """True when ``query`` counts/lists inbox unread only (Gmail badge scope)."""
    tokens = set((query or "").strip().lower().split())
    return tokens == {"in:inbox", "is:unread"} or tokens == {"is:unread"}


def build_gmail_query(text: str, now: datetime | None = None, user=None) -> str:
    """Translate a natural-language mail request into a Gmail search query.

    ``user`` is optional: pass it whenever available (the real, executing
    turn) to get full sender resolution (name/alias/nickname/partial-email, not
    just an exact address); omitted callers still get a workable literal
    ``from:"<hint>"`` search.
    """
    raw = (text or "").strip()
    if not raw:
        return ""
    # Attention/reply analysis over mail ("need my immediate attention or a
    # reply today") is unread-set analysis, not a keyword search — never let
    # "today"/"important"/conversational filler compile into operators.
    if is_broad_unread_listing(raw) or is_unread_attention_ask(raw):
        return inbox_unread_query()
    # Already Gmail syntax → trust the caller.
    if _OPERATOR_RE.search(raw):
        return raw

    low = raw.lower()
    today = _today(now)
    parts: list[str] = []
    consumed = low  # matched phrases are removed so they don't linger as keywords

    def take(pattern: str) -> None:
        nonlocal consumed
        consumed = re.sub(pattern, " ", consumed, flags=re.I)

    # --- date range ---
    # "day before yesterday" must win before bare "yesterday" (which is a
    # substring of that phrase).
    if re.search(r"\bday\s+before\s+yesterday\b", low):
        start = today - timedelta(days=2)
        parts.append(f"after:{_gdate(start)} before:{_gdate(today - timedelta(days=1))}")
        take(r"\bday\s+before\s+yesterday\b")
    elif re.search(r"\b(today|tonight)\b", low) or re.search(r"\bthis\s+(morning|afternoon|evening|night)\b", low):
        parts.append(f"after:{_gdate(today)} before:{_gdate(today + timedelta(days=1))}")
        take(r"\b(today|tonight)\b")
        take(r"\bthis\s+(morning|afternoon|evening|night)\b")
    elif re.search(r"\byesterday\b", low):
        parts.append(f"after:{_gdate(today - timedelta(days=1))} before:{_gdate(today)}")
        take(r"\byesterday\b")
    else:
        m = re.search(r"\b(?:last|past|previous)\s+(\d+)\s+days?\b", low)
        if m:
            parts.append(f"newer_than:{int(m.group(1))}d")
            take(r"\b(?:last|past|previous)\s+\d+\s+days?\b")
        elif re.search(r"\b(this|last|past|previous)\s+week\b", low):
            parts.append("newer_than:7d")
            take(r"\b(this|last|past|previous)\s+week\b")
        elif re.search(r"\b(this|last|past|previous)\s+month\b", low):
            parts.append("newer_than:30d")
            take(r"\b(this|last|past|previous)\s+month\b")

    # --- specific calendar date ("from July 10", "on Monday", "2026-07-10") ---
    # Only when no relative range above already set the window. Consumed so the
    # date is never mistaken for a sender ("from July 10") or a leftover keyword.
    if not any(p.startswith(("after:", "newer_than:")) for p in parts):
        date_clause, matched = _extract_specific_date(consumed, today)
        if date_clause:
            parts.append(date_clause)
            take(re.escape(matched))

    # --- flags ---
    # Unread synonyms → Gmail's is:unread. Never leave "not"/"seen" as leftover
    # full-text terms (Gmail does not understand "not seen"). Bare "pending" is
    # only unread when a mail noun is present — "approvals are pending" stays an
    # approval search, not is:unread.
    _UNREAD_RE = (
        r"\b(?:unread|unseen|"
        r"not\s+(?:yet\s+)?(?:read|seen)|"
        r"haven'?t\s+(?:yet\s+)?read|"
        r"have\s+not\s+(?:yet\s+)?read|"
        r"still\s+(?:not\s+)?(?:read|seen))\b"
    )
    if re.search(_UNREAD_RE, low, re.I):
        parts.append("is:unread")
        take(_UNREAD_RE)
    elif (
        re.search(r"\bpending\b", low)
        and re.search(r"\b(?:e-?)?mails?|messages?|inbox\b", low)
        and not re.search(r"\bapprovals?\b|\bpending\s+approval\b", low)
    ):
        parts.append("is:unread")
        take(r"\bpending\b")
    if re.search(r"\b(with\s+)?(attachment|attachments|attached)\b", low):
        parts.append("has:attachment")
        take(r"\b(with\s+)?(attachment|attachments|attached)\b")

    # --- folders/categories (inbox/starred/important/spam/trash/sent/drafts/
    # category:*) -- first match wins per query; consuming the matched text
    # keeps it from also lingering as a leftover keyword below.
    for pattern, operator in _FOLDER_OPERATORS:
        if pattern.search(consumed):
            parts.append(operator)
            take(pattern.pattern)
            break

    # --- action-based / semantic categories (invoices, approvals, meeting
    # invitations, resumes, purchase orders, contracts, travel confirmations,
    # OTP, receipts, shipping, job applications) ---
    for pattern, term_group in _ACTION_CATEGORY_TERMS:
        if pattern.search(consumed):
            parts.append(term_group)
            take(pattern.pattern)
            break

    # --- sender: "from <name or address>" (multi-word aware) ---
    hint = extract_sender_hint(consumed)
    if hint:
        clause = resolve_sender_clause(user, hint) if user is not None else f'from:"{hint}"'
        parts.append(clause)
        consumed = re.sub(r"\bfrom\s+" + re.escape(hint), " ", consumed, count=1, flags=re.I)
    else:
        # No explicit "from" -- a possessive or send-verb names the sender
        # ("Read Taj's email", "what Gemini sent yesterday"). Runs on the ORIGINAL
        # text so the capitalised-name rule can tell a person from a filler word.
        imp_name, imp_match = extract_implicit_sender(raw)
        if imp_name:
            clause = resolve_sender_clause(user, imp_name) if user is not None else f'from:"{imp_name.lower()}"'
            parts.append(clause)
            # Consume the matched phrase (and any dangling ``'s``) so neither the
            # name nor the verb lingers as a free-text keyword.
            consumed = re.sub(re.escape(imp_match.lower()) + r"'?s?", " ", consumed, count=1)
            consumed = re.sub(re.escape(imp_name.lower()) + r"'s", " ", consumed, count=1)

    # --- leftover keywords ---
    # Strip surrounding punctuation and a dangling possessive ("emails.", "'s",
    # "it.") before the filler check, so trailing tokens from natural phrasing
    # don't survive as bogus full-text search terms.
    words = []
    for tok in re.findall(r"[a-z0-9@._'\-]+", consumed):
        w = re.sub(r"'s$", "", tok.strip(".'\"-"))
        if w and w not in _FILLER and len(w) > 1:
            words.append(w)
    parts.extend(words)

    built = " ".join(p for p in parts if p).strip() or "in:inbox"
    # Bare is:unread matches mail outside the inbox (Promotions, custom labels,
    # etc.) — Gmail's unread badge is inbox-only.
    if built == "is:unread":
        return inbox_unread_query()
    return built


def has_filters_beyond_unread(message: str) -> bool:
    """True when a mail request carries a filter that a plain "list unread" can't
    honour — a sender, a date, a folder/category, an attachment or action
    category. Used to promote "unread emails from Taj" / "unread from yesterday"
    from ``gmail_list_unread`` (which ignores everything but the unread flag) to a
    full ``gmail_search_messages`` so the sender/date survive."""
    # "Need attention today" / "important or require a response" is analysis of
    # the unread set — "today" and "important" here are NOT search filters.
    if is_unread_attention_ask(message):
        return False
    low = (message or "").lower()
    if extract_sender_hint(message):
        return True
    if extract_implicit_sender(message)[0]:  # "Taj's unread email", "what Gemini sent"
        return True
    if _TIME_CUE_RE.search(low):
        return True
    if _extract_specific_date(low, _today(None))[0]:
        return True
    if re.search(r"\b(attachment|attachments|attached)\b", low):
        return True
    if any(p.search(low) for p, _ in _FOLDER_OPERATORS):
        return True
    if any(p.search(low) for p, _ in _ACTION_CATEGORY_TERMS):
        return True
    return False


def is_search_refinement(text: str) -> bool:
    """True when a short message ("yesterday", "unread", "from Amazon") should
    continue an active email search instead of being treated as a new request."""
    low = (text or "").lower().strip()
    if not low:
        return False
    if _TIME_CUE_RE.search(low):
        return True
    if re.search(r"\bunread\b|\bnot\s+(?:yet\s+)?(?:read|seen)\b|\bunseen\b|\bpending(?!\s+approval)\b", low):
        return True
    if re.match(r"^from\s+\S+", low):
        return True
    return False


_BROAD_LISTING_RE = re.compile(
    r"what(?:'s| is| are)?\s+(?:in\s+)?my\s+(?:mails?|emails?|inbox)\b"
    r"|show\s+me\s+my\s+(?:mails?|emails?|inbox)\b"
    r"|list\s+my\s+(?:mails?|emails?)\b"
    r"|check\s+my\s+(?:mails?|emails?|inbox)\b"
    r"|my\s+inbox\b",
    re.I,
)


_UNREAD_CUE_RE = re.compile(
    r"\b(?:unread|unseen)\b|\bnot\s+(?:yet\s+)?(?:read|seen)\b"
    r"|\bhaven'?t\s+(?:yet\s+)?read\b|\bhave\s+not\s+(?:yet\s+)?read\b",
    re.I,
)
_MAIL_NOUN_RE = re.compile(r"\b(?:(?:e-?)?mails?|messages?|inbox|gmail)\b", re.I)

# "Need attention / a reply / a response" is analysis of the current unread
# set (or prior result set), not a Gmail keyword search. Bare "important
# email" still maps to is:important via _FOLDER_OPERATORS; only the
# attention/reply phrasing (or important+reply/response) takes this path.
_ATTENTION_ASK_RE = re.compile(
    r"\b(?:need(?:s)?|require(?:s)?)\s+(?:my\s+)?"
    r"(?:immediate\s+)?(?:attention|a\s+reply|a\s+response|reply|response)\b"
    r"|\bimmediate\s+attention\b"
    r"|\b(?:important|actionable).{0,50}\b(?:reply|response|attention)\b"
    r"|\b(?:reply|response|attention).{0,50}\b(?:important|actionable)\b",
    re.I,
)


def is_attention_ask(message: str) -> bool:
    """True when the user wants actionable / reply-needed mail highlighted."""
    return bool(_ATTENTION_ASK_RE.search(message or ""))


def is_unread_attention_ask(message: str) -> bool:
    """Attention/reply analysis over mail — compile as inbox unread, never as
    leftover conversational keywords ("thanks", "matching", "attention")."""
    if not is_attention_ask(message):
        return False
    low = (message or "").lower()
    return bool(_MAIL_NOUN_RE.search(low) or _UNREAD_CUE_RE.search(low))


def is_broad_unread_listing(message: str) -> bool:
    """True for a bare unread-mail listing ("what are my unread mails?") — an
    unread cue plus a mail noun with no filter a plain unread list can't honour
    (sender/date/folder/attachment/action category — the same
    :func:`has_filters_beyond_unread` signals the tool router keys off). Count
    phrasings ("how many unread") never reach the caller's check: they route to
    the dedicated count tool first (see intent_router.py)."""
    if is_unread_attention_ask(message):
        return True
    low = (message or "").lower()
    if not (_UNREAD_CUE_RE.search(low) and _MAIL_NOUN_RE.search(low)):
        return False
    return not has_filters_beyond_unread(message)


def is_broad_mail_listing(message: str) -> bool:
    """True for an unscoped "what's in my inbox"/"show me my mail" style
    request -- as opposed to a narrower search (a named sender, unread,
    starred, an action category like invoices/approvals, a date range) that
    still wants the richer per-message shape.

    Matches "broad" here to exactly what actually compiles down to a trivial,
    unscoped ``in:inbox`` query -- reusing the same signals
    :func:`build_gmail_query` itself keys off, rather than maintaining a
    second, independent notion of "narrow" that could drift out of sync with
    the compiler.
    """
    low = (message or "").lower()
    if not _BROAD_LISTING_RE.search(low):
        return False
    if extract_sender_hint(message):
        return False
    if re.search(r"\bunread\b", low):
        return False
    if _TIME_CUE_RE.search(low):
        return False
    if any(pattern.search(low) for pattern, _ in _FOLDER_OPERATORS):
        return False
    if any(pattern.search(low) for pattern, _ in _ACTION_CATEGORY_TERMS):
        return False
    return True
