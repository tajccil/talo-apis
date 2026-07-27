"""Read-response layer: turn retrieved data into an answer-first natural reply.

Distinct from ``reasoning.py`` (which UNDERSTANDS the request — intent, inquiries,
follow-ups) — this module GENERATES the response once data is in hand: a short
sentence that answers the user's question, then grouped bullets, then noteworthy
highlights, with the structured result kept alongside so the frontend can still show
clickable cards (hybrid). LLM-first via ``llm_extractor.summarize`` with a
deterministic template fallback, so a reply is never blank and never invented.

Shared across services: each service passes its already-retrieved rows; the
summariser and empty-state are parameterised by domain, not duplicated per tool.
"""
from __future__ import annotations

import json
import re

from app.automation import llm_extractor

_SECURITY_RE = re.compile(
    r"\b(verif\w*|otp|one[- ]?time|login code|security code|2fa|two[- ]factor|"
    r"password reset|single[- ]use code|authenticat\w*)\b",
    re.I,
)
_FAILED_RE = re.compile(
    r"\b(delivery (status|failure)|undeliverable|failed|not delivered|mailer-daemon)\b", re.I
)
_INVOICE_RE = re.compile(r"\b(invoice|receipt|payment|billing|statement)\b", re.I)

# Automated-mail sources grouped to one line in the unread summary instead of
# a bullet each. Order matters: a "notifications-noreply@linkedin.com" sender
# must land in the LinkedIn bucket, not the generic no-reply one.
_AUTOMATED_GROUPS: list[tuple[str, re.Pattern]] = [
    ("LinkedIn notification", re.compile(r"\blinkedin\b", re.I)),
    ("DMARC report", re.compile(r"\bdmarc\b", re.I)),
    ("newsletter", re.compile(r"\bnewsletters?\b|\bdigest\b|\bunsubscribe\b", re.I)),
    ("automated notification", re.compile(
        r"\bno[-_.]?reply\b|\bdo[-_.]?not[-_.]?reply\b|\bdonotreply\b"
        r"|\bnotifications?@|\bmailer@|\balerts?@|\bupdates?@|\bmarketing@"
        r"|\bnewsletter@|\bpromotions?\b", re.I)),
]

# Explicit ask for the itemised list ("list my unread emails", "show all of
# them") — skips the summary-first grouping and returns one bullet per email.
_FULL_LIST_RE = re.compile(
    r"\blist\b|\bfull list\b|\ball of them\b|\bshow (?:me )?all\b|\beach\b|\bevery\b",
    re.I,
)

_UNREAD_Q_RE = re.compile(
    r"\bunread\b|\bunseen\b|\bnot\s+(?:yet\s+)?(?:read|seen)\b"
    r"|\bhaven'?t\s+(?:yet\s+)?read\b|\bhave\s+not\s+(?:yet\s+)?read\b",
    re.I,
)

_EMAIL_SYSTEM = (
    "You summarise a user's emails conversationally, like a helpful assistant. "
    "Answer the user's actual question in the FIRST sentence (how many / from whom). "
    "Then list the emails as short bullets '• Sender — Subject'. If any are "
    "security/verification codes, failed deliveries, invoices, or have attachments, add a "
    "one-line note at the end. Use ONLY the emails provided — never invent senders, "
    "subjects, or counts. Be concise; no preamble like 'Here is a summary'."
)


def _msg_text(m: dict) -> str:
    return f"{m.get('subject') or ''} {m.get('from') or m.get('sender') or ''}"


def detect_email_highlights(messages: list[dict]) -> list[str]:
    """Human-readable notes about noteworthy messages (counts only; never invented)."""
    notes: list[str] = []
    security = sum(1 for m in messages if _SECURITY_RE.search(_msg_text(m)))
    attachments = sum(1 for m in messages if m.get("has_attachment") or m.get("attachments"))
    failed = sum(1 for m in messages if _FAILED_RE.search(_msg_text(m)))
    invoices = sum(1 for m in messages if _INVOICE_RE.search(_msg_text(m)))
    if security:
        notes.append(f"{security} {'is' if security == 1 else 'are'} security/verification "
                     f"{'email' if security == 1 else 'emails'}")
    if attachments:
        notes.append(f"{attachments} {'has' if attachments == 1 else 'have'} an attachment")
    if failed:
        notes.append(f"{failed} {'is a' if failed == 1 else 'are'} failed "
                     f"{'delivery' if failed == 1 else 'deliveries'}")
    if invoices:
        notes.append(f"{invoices} relate{'s' if invoices == 1 else ''} to invoices/billing")
    return notes


def _deterministic_email_summary(messages: list[dict]) -> str:
    n = len(messages)
    lead = f"You have {n} email{'s' if n != 1 else ''} matching your request."
    lines = []
    for m in messages[:10]:
        sender = m.get("from") or m.get("sender") or "Unknown"
        subject = (m.get("subject") or "(no subject)").strip()
        lines.append(f"• {sender} — {subject}")
    notes = detect_email_highlights(messages)
    tail = ("\n\n" + "; ".join(notes)[:1].upper() + "; ".join(notes)[1:] + ".") if notes else ""
    return f"{lead}\n\n" + "\n".join(lines) + tail


def classify_automated(m: dict) -> str | None:
    """The automated-mail group label for a message, or None when it looks
    personal/direct (a real correspondent)."""
    text = _msg_text(m)
    for label, rx in _AUTOMATED_GROUPS:
        if rx.search(text):
            return label
    return None


def wants_full_list(question: str) -> bool:
    """True when the user explicitly asked for the itemised list."""
    return bool(_FULL_LIST_RE.search(question or ""))


def _needs_attention(m: dict) -> bool:
    """Actionable even when the sender is automated (OTP, bounce, invoice)."""
    text = _msg_text(m)
    return bool(_SECURITY_RE.search(text) or _FAILED_RE.search(text) or _INVOICE_RE.search(text))


_UNREAD_SYSTEM = (
    "You summarise a user's UNREAD emails, summary-first, like a helpful assistant. "
    "The user prompt gives Total unread count — that number is AUTHORITATIVE. Open "
    "with exactly 'You have N unread emails.' (or 'at least N' when told the count "
    "is approximate). The JSON list is only a sample page — its length is NOT the "
    "mailbox total; never report the page size when Total unread count differs. "
    "Then bullet ONLY the emails that look like they need the user's attention "
    "(a real person writing to them, a security/verification code, a failed "
    "delivery, an invoice) as '• Sender — Subject'. Fold the automated rest "
    "(LinkedIn, DMARC reports, newsletters, no-reply notifications) into ONE short "
    "line with counts per source (e.g. '5 from LinkedIn, 3 DMARC reports') — do "
    "NOT bullet them individually. If nothing needs attention, say so plainly. "
    "End by offering the full list. Use ONLY the emails provided for senders and "
    "subjects — never invent those. Be concise; no preamble."
)

_LEADING_UNREAD_COUNT_RE = re.compile(
    r"^\s*you have (?:at least )?\d+ unread emails?[.!]?\s*",
    re.I,
)


def _unread_count_lead(n: int, *, exact: bool) -> str:
    """Authoritative first sentence — never derived from page length alone."""
    if exact:
        return f"You have {n} unread email{'s' if n != 1 else ''}."
    return f"You have at least {n} unread email{'s' if n != 1 else ''}."


def _force_unread_lead(text: str, lead: str) -> str:
    """Replace any model-invented count lead with the authoritative one."""
    rest = _LEADING_UNREAD_COUNT_RE.sub("", (text or "").strip(), count=1).lstrip("\n")
    return f"{lead}\n\n{rest}" if rest else lead


def _deterministic_unread_summary(messages: list[dict], total: int,
                                  *, exact: bool = True) -> str:
    attention: list[dict] = []
    groups: dict[str, int] = {}
    for m in messages:
        label = classify_automated(m)
        if label is None or _needs_attention(m):
            attention.append(m)
        else:
            groups[label] = groups.get(label, 0) + 1
    parts = [_unread_count_lead(total, exact=exact)]
    if attention:
        bullets = "\n".join(
            f"• {m.get('from') or m.get('sender') or 'Unknown'} — "
            f"{(m.get('subject') or '(no subject)').strip()}"
            for m in attention[:8]
        )
        parts.append("Worth a look:\n" + bullets)
    if groups:
        grouped = ", ".join(f"{c} {label}{'s' if c != 1 else ''}" for label, c in groups.items())
        if attention:
            parts.append(f"The rest is automated mail you can likely skip: {grouped}.")
        else:
            parts.append("Nothing here looks like it needs action — it's all "
                         f"automated mail: {grouped}.")
    parts.append("Want the full list?")
    return "\n\n".join(parts)


def summarize_unread_email(config, question: str, messages: list[dict],
                           total: int | None = None) -> str:
    """Summary-first unread reply: total count first, actionable emails
    bulleted, automated mail grouped to one line with counts, full list only
    on explicit request (LLM, else deterministic).

    ``total`` is the mailbox unread count (e.g. Gmail ``threadsUnread``). The
    ``messages`` list is only a listing page — never treat ``len(messages)`` as
    the full unread total. When ``total`` is missing, say "at least N" from the
    page rather than implying the page size is the whole mailbox.
    """
    if not messages:
        return empty_state_email(question or "unread")
    page_n = len(messages)
    if total is not None:
        n = max(int(total), page_n)
        exact = True
    else:
        n = page_n
        exact = False
    lead = _unread_count_lead(n, exact=exact)
    compact = [
        {"from": m.get("from") or m.get("sender"), "subject": m.get("subject"),
         "date": m.get("date")}
        for m in messages
    ]
    approx = "" if exact else " (approximate — say 'at least'; JSON length is only a page)"
    prompt = (
        f"User asked: {question!r}\n"
        f"Total unread count (AUTHORITATIVE): {n}{approx}\n\n"
        f"Emails sample page (JSON — NOT the full mailbox):\n"
        f"{json.dumps(compact, ensure_ascii=False)}"
    )
    llm = llm_extractor.summarize(config, _UNREAD_SYSTEM, prompt)
    if llm:
        return _force_unread_lead(llm, lead)
    return _deterministic_unread_summary(messages, n, exact=exact)

def summarize_email(config, question: str, messages: list[dict],
                    total: int | None = None) -> str:
    """Answer-first NL summary of an email result set (LLM, else deterministic)."""
    if not messages:
        return empty_state_email(question)
    from app.automation import gmail_query  # local: avoid import cycle at module load
    if (
        (_UNREAD_Q_RE.search(question or "") or gmail_query.is_attention_ask(question))
        and not wants_full_list(question)
    ):
        return summarize_unread_email(config, question, messages, total)
    compact = [
        {"from": m.get("from") or m.get("sender"), "subject": m.get("subject"),
         "date": m.get("date"),
         "has_attachment": bool(m.get("has_attachment") or m.get("attachments"))}
        for m in messages[:10]
    ]
    prompt = f"User asked: {question!r}\n\nEmails (JSON):\n{json.dumps(compact, ensure_ascii=False)}"
    return llm_extractor.summarize(config, _EMAIL_SYSTEM, prompt) or _deterministic_email_summary(messages)


def empty_state_email(message: str) -> str:
    """Friendly empty-state for a Gmail *search* miss. Gmail is read-only, so
    NEVER offer to create mail. Distinct from :func:`empty_filter_miss` (active
    list had rows, none matched an in-memory filter)."""
    from app.automation import gmail_query  # local: avoid import cycle at module load
    low = (message or "").lower()
    if "unread" in low or gmail_query.is_attention_ask(message):
        return "You don't have any unread emails. You're all caught up."
    return "I couldn't find any emails matching your request. You're all caught up."


def empty_filter_miss(displayed: int, filter_desc: str = "that filter") -> str:
    """Empty-state when the active list is non-empty but an in-memory filter
    matched nothing — not a Gmail search miss."""
    n = max(int(displayed), 0)
    noun = "email" if n == 1 else "emails"
    return f"None of the {n} displayed {noun} appear to match {filter_desc}."


def _partition_priority(messages: list[dict]) -> tuple[list[dict], list[tuple[str, dict]]]:
    """Split a cached result set into actionable vs automated-can-wait."""
    priority: list[dict] = []
    waiting: list[tuple[str, dict]] = []
    for m in messages:
        label = classify_automated(m)
        if label is None or _needs_attention(m):
            priority.append(m)
        else:
            waiting.append((label, m))
    return priority, waiting


def _bullet_rows(rows: list[dict], limit: int = 8) -> str:
    return "\n".join(
        f"• {m.get('from') or m.get('sender') or 'Unknown'} — "
        f"{(m.get('subject') or '(no subject)').strip()}"
        for m in rows[:limit]
    )


def _page_scope_lead(messages: list[dict], total: int | None) -> str:
    """Qualify analysis as covering the displayed page vs a larger total."""
    page_n = len(messages)
    if total is not None and int(total) > page_n:
        return (f"Based on the {page_n} emails currently displayed "
                f"(of {int(total)} total), and subject lines only:")
    return f"Based on these {page_n} emails (subject lines only):"


def _categorize_cached_emails(messages: list[dict], total: int | None = None) -> str:
    buckets: dict[str, list[dict]] = {
        "Work / personal": [],
        "Automated alerts": [],
        "Newsletters": [],
        "Other automated": [],
    }
    for m in messages:
        label = classify_automated(m)
        if label is None:
            buckets["Work / personal"].append(m)
        elif label == "newsletter":
            buckets["Newsletters"].append(m)
        elif label in ("LinkedIn notification", "DMARC report", "automated notification"):
            buckets["Automated alerts"].append(m)
        else:
            buckets["Other automated"].append(m)
    parts = [_page_scope_lead(messages, total)]
    for name, rows in buckets.items():
        if not rows:
            continue
        parts.append(f"{name} ({len(rows)}):\n" + _bullet_rows(rows))
    return "\n\n".join(parts)


def analyze_cached_emails(config, question: str, messages: list[dict],
                          total: int | None = None) -> str:
    """Analyse an already-retrieved email set — priority / reply / summarise /
    urgency / categorise / can-wait. Never searches Gmail; deterministic with
    optional LLM for set summaries. ``messages`` is the conversation's
    activeEmailResults cache. When ``total`` > len(messages), qualify that
    analysis covers the displayed page only."""
    from app.automation import gmail_query  # local: avoid import cycle

    if not messages:
        return ("I don't have a recent email list to analyse. "
                "Ask me to show your unread emails first.")
    low = (question or "").lower()
    # Attention / reply-needed: reuse the unread summary shape when the ask
    # is that family (preserves existing follow-up copy).
    if gmail_query.is_attention_ask(question) and not wants_full_list(question):
        return summarize_unread_email(
            config, question, messages,
            total=total if total is not None else len(messages),
        )
    # Plural "summarise them" / short summary over the cached set.
    if re.search(r"\bsummar|\b(?:short|brief)\s+summary\b", low):
        body = summarize_email(config, question, messages, total=total)
        if total is not None and int(total) > len(messages):
            return f"{_page_scope_lead(messages, total)}\n\n{body}"
        return body
    if re.search(r"\b(?:categor\w*|group)\b", low):
        return _categorize_cached_emails(messages, total=total)

    priority, waiting = _partition_priority(messages)
    want_wait = bool(re.search(r"\bcan\s+wait\b|\bskip\b|\blater\b|\blow\s+priority\b", low))
    want_urgent = bool(re.search(
        r"\bmatter\b|\burgent\b|\burgency\b|\btoday\b|\baction\b|\bfirst\b|\bpriorit|\bimportant\b",
        low,
    ))

    if want_wait:
        if waiting:
            groups: dict[str, int] = {}
            for label, _ in waiting:
                groups[label] = groups.get(label, 0) + 1
            grouped = ", ".join(
                f"{c} {label}{'s' if c != 1 else ''}" for label, c in groups.items()
            )
            return (f"These can likely wait — automated mail: {grouped}.\n\n"
                    "Want me to prioritise the ones that need action instead?")
        if priority:
            return ("Nothing in this list looks like safe-to-skip automated mail. "
                    "I'd still glance at:\n" + _bullet_rows(priority))
        return "I don't see anything clear to deprioritise in this list."

    scope = _page_scope_lead(messages, total)
    if priority:
        lead = ("I'd deal with these first:" if re.search(r"\bdeal\b|\bfirst\b|\bpriorit", low)
                else "These look most worth attention:")
        if want_urgent:
            lead = "These look most time-sensitive from the subjects:"
        parts = [scope, lead, _bullet_rows(priority)]
        if waiting:
            groups = {}
            for label, _ in waiting:
                groups[label] = groups.get(label, 0) + 1
            grouped = ", ".join(
                f"{c} {label}{'s' if c != 1 else ''}" for label, c in groups.items()
            )
            parts.append(f"The rest can wait ({grouped}).")
        return "\n\n".join(parts)

    if waiting:
        groups = {}
        for label, _ in waiting:
            groups[label] = groups.get(label, 0) + 1
        grouped = ", ".join(
            f"{c} {label}{'s' if c != 1 else ''}" for label, c in groups.items()
        )
        return (f"{scope}\n\nNothing here looks urgent — it's mostly automated mail "
                f"you can likely skip: {grouped}.")
    return _deterministic_email_summary(messages)
