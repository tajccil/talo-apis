"""Natural-language → Gmail search-query builder.

The automation chat lets users ask for mail in plain English ("what mails did I
get today", "unread from Amazon", "emails yesterday"). Gmail's API expects the
query in *Gmail search syntax*, so a raw sentence like ``what mails did I get
today`` becomes a full-text search for those literal words and matches nothing.

``build_gmail_query`` translates the sentence into real Gmail operators
(``after:``/``before:``, ``newer_than:``, ``from:``, ``is:unread``,
``has:attachment``) and keeps any leftover keywords, so the search actually
returns the right mail. If the text already looks like Gmail syntax it is passed
through unchanged. The module is deterministic and stdlib-only.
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
    "you", "could", "can", "would", "some", "in",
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


def _today(now: datetime | None) -> date:
    if isinstance(now, datetime):
        return now.date()
    if isinstance(now, date):
        return now
    return datetime.now().date()


def _gdate(d: date) -> str:
    return d.strftime("%Y/%m/%d")


def build_gmail_query(text: str, now: datetime | None = None) -> str:
    """Translate a natural-language mail request into a Gmail search query."""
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

    # --- sender: "from <name>" (skip time words / pronouns / bare numbers) ---
    m = re.search(r"\bfrom\s+([a-z0-9._%+\-@']+)", consumed, re.I)
    if m:
        who = m.group(1)
        if not who.isdigit() and who.lower() not in ({"today", "yesterday", "me", "now"} | _DOW):
            parts.append(f"from:{who}")
            consumed = re.sub(r"\bfrom\s+[a-z0-9._%+\-@']+", " ", consumed, count=1, flags=re.I)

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
