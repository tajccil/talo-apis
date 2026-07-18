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
}

_DOW = {"monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"}

# Relative-time phrases used to recognise a bare refinement ("yesterday") that
# should continue an active email search rather than be treated as off-topic.
_TIME_CUE_RE = re.compile(
    r"\b(today|tonight|yesterday|this\s+week|last\s+week|past\s+week|"
    r"this\s+month|last\s+month|past\s+month|"
    r"(?:last|past|previous)\s+\d+\s+days?)\b",
    re.I,
)

# Folder/category phrases -> the Gmail operator that scopes a search to them.
# All of these run through the same generic search (`gmail_search_messages`),
# so no dedicated connector method is needed per folder -- see gmail_connector.py.
_FOLDER_OPERATORS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\bstarred\b", re.I), "is:starred"),
    (re.compile(r"\bimportant\b", re.I), "is:important"),
    (re.compile(r"\b(spam|junk)\b", re.I), "in:spam"),
    (re.compile(r"\b(trash|deleted|bin)\b", re.I), "in:trash"),
    (re.compile(r"\bsent\b", re.I), "in:sent"),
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
# invoice" yields "John Smith", not "John Smith about the invoice".
_SENDER_BOUNDARY_WORDS = {
    "about", "regarding", "concerning", "today", "tonight", "yesterday",
    "unread", "with", "that", "which", "and", "or", "who", "please",
} | _DOW


def _today(now: datetime | None) -> date:
    if isinstance(now, datetime):
        return now.date()
    if isinstance(now, date):
        return now
    return datetime.now().date()


def _gdate(d: date) -> str:
    return d.strftime("%Y/%m/%d")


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
    return hint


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
    if re.search(r"\b(today|tonight)\b", low):
        parts.append(f"after:{_gdate(today)} before:{_gdate(today + timedelta(days=1))}")
        take(r"\b(today|tonight)\b")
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

    # --- flags ---
    if re.search(r"\bunread\b", low):
        parts.append("is:unread")
        take(r"\bunread\b")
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

    # --- leftover keywords ---
    words = [w for w in re.findall(r"[a-z0-9@._'\-]+", consumed) if w not in _FILLER and len(w) > 1]
    parts.extend(words)

    return " ".join(p for p in parts if p).strip() or "in:inbox"


def is_search_refinement(text: str) -> bool:
    """True when a short message ("yesterday", "unread", "from Amazon") should
    continue an active email search instead of being treated as a new request."""
    low = (text or "").lower().strip()
    if not low:
        return False
    if _TIME_CUE_RE.search(low):
        return True
    if re.search(r"\bunread\b", low):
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
