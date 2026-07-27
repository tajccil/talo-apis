"""Read-response layer: turn retrieved data into an answer-first natural reply.

Distinct from ``reasoning.py`` (which UNDERSTANDS the request — intent, inquiries,
follow-ups) — this module GENERATES the response once data is in hand.

For mailbox reads the default is **summary-first**: count + actionable highlights +
automated de-emphasis, with an offer to expand into a full list. Explicit
list/details requests still get the bullet list. LLM-first via
``llm_extractor.summarize`` with a deterministic template fallback, so a reply is
never blank and never invented.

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
_APPROVAL_RE = re.compile(
    r"\b(approv\w*|sign[- ]?off|for your review|needs your|awaiting your|"
    r"please review|action required|respond by|rsvp)\b",
    re.I,
)
_MEETING_RE = re.compile(
    r"\b(meeting|invite|invitation|calendar invite|appointment|webinar)\b", re.I
)
_AUTOMATED_SUBJECT_RE = re.compile(
    r"\b(newsletter|digest|unsubscribe|weekly update|daily update|"
    r"notification|alert|promo(?:tion)?s?|deal of|sale ends)\b",
    re.I,
)

# Explicit asks for the full subject list / per-message details — keep these on
# the bullet-list path so "list my unread" / "show all of them" still dump rows.
_EXPLICIT_LIST_RE = re.compile(
    r"\b(?:"
    r"list(?:\s+(?:out|them|all|every|my|the))?"
    r"|show(?:\s+me)?\s+(?:all|every|each|the\s+full|the\s+entire)"
    r"|full\s+list|entire\s+list|every\s+(?:single\s+)?(?:one|email|mail|message)"
    r"|all\s+(?:of\s+)?(?:them|my\s+)?(?:emails?|mails?|messages?)"
    r"|one\s+by\s+one|itemi[sz]e"
    r"|give\s+me\s+(?:the\s+)?(?:full\s+)?(?:list|details|breakdown)"
    r"|details?\s+(?:of|for|on)\s+(?:each|every|all|them|my)"
    r")\b",
    re.I,
)

_EMAIL_SYSTEM = (
    "You summarise a user's emails conversationally, like a helpful assistant. "
    "Answer the user's actual question in the FIRST sentence (how many / from whom). "
    "DEFAULT to a short summary: highlight the few actionable/personal emails by "
    "name+subject, group or briefly mention automated/newsletter/notification mail "
    "without listing every subject, and end by offering the full list if they want "
    "it. Only dump every email as '• Sender — Subject' bullets when the user "
    "explicitly asked to list/show all/details. Use ONLY the emails provided — "
    "never invent senders, subjects, or counts. Be concise; no preamble like "
    "'Here is a summary'."
)

_MAX_ACTIONABLE_HIGHLIGHTS = 3
_MAX_AUTOMATED_SENDERS = 4
_MAX_LIST_BULLETS = 10


def _msg_text(m: dict) -> str:
    return f"{m.get('subject') or ''} {m.get('from') or m.get('sender') or ''}"


def _from_raw(m: dict) -> str:
    return (m.get("from") or m.get("sender") or "").strip()


def _sender_display(m: dict) -> str:
    raw = _from_raw(m)
    if not raw:
        return "Unknown"
    # "Name <addr@x.com>" → Name; bare address stays as-is.
    m_angle = re.match(r'^\s*"?([^"<]*?)"?\s*<([^>]+)>\s*$', raw)
    if m_angle:
        return (m_angle.group(1).strip() or m_angle.group(2).strip())
    return raw


def _sender_email(m: dict) -> str:
    raw = _from_raw(m)
    if not raw:
        return ""
    m_angle = re.search(r"<([^>]+)>", raw)
    if m_angle:
        return m_angle.group(1).strip().lower()
    if "@" in raw:
        return raw.strip().lower()
    return ""


def _is_automated_message(m: dict) -> bool:
    """True for machine/newsletter/notification mail we should de-emphasize."""
    from app.services.sender_resolution_service import _is_automated_address

    email = _sender_email(m)
    if email and _is_automated_address(email):
        return True
    return bool(_AUTOMATED_SUBJECT_RE.search(_msg_text(m)))


def _is_actionable_message(m: dict) -> bool:
    """True for mail that looks like it needs a human response or decision.

    Automated senders never count as actionable even if the subject happens to
    contain an action word (e.g. a newsletter titled 'Action required: sale').
    """
    if _is_automated_message(m):
        return False
    hay = _msg_text(m)
    if _APPROVAL_RE.search(hay) or _INVOICE_RE.search(hay) or _MEETING_RE.search(hay):
        return True
    if _SECURITY_RE.search(hay) or _FAILED_RE.search(hay):
        return True
    # A real person (non-automated From) with no category cue still counts as
    # worth surfacing — personal mail is the whole point of an unread digest.
    return bool(_sender_email(m) or _from_raw(m))


def wants_explicit_list(message: str) -> bool:
    """True when the user asked for the full subject list / per-message details."""
    return bool(_EXPLICIT_LIST_RE.search(message or ""))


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


def _bullet_line(m: dict) -> str:
    subject = (m.get("subject") or "(no subject)").strip()
    return f"• {_sender_display(m)} — {subject}"


def _list_email_summary(messages: list[dict], *, unread: bool = False) -> str:
    """Full subject dump — used when the user explicitly asked to list/show all."""
    n = len(messages)
    kind = "unread email" if unread else "email"
    lead = f"You have {n} {kind}{'s' if n != 1 else ''}:"
    lines = [_bullet_line(m) for m in messages[:_MAX_LIST_BULLETS]]
    more = n - _MAX_LIST_BULLETS
    if more > 0:
        lines.append(f"• …and {more} more")
    notes = detect_email_highlights(messages)
    tail = ("\n\n" + "; ".join(notes)[:1].upper() + "; ".join(notes)[1:] + ".") if notes else ""
    return f"{lead}\n" + "\n".join(lines) + tail


def _summary_first_email(messages: list[dict], question: str) -> str:
    """Intelligent digest: highlight actionable, de-emphasize automated, offer list."""
    unread = "unread" in (question or "").lower()
    n = len(messages)
    kind = "unread email" if unread else "email"
    lead = f"You have {n} {kind}{'s' if n != 1 else ''}."

    if n == 1:
        m = messages[0]
        line = f"{_sender_display(m)} — {(m.get('subject') or '(no subject)').strip()}"
        if _is_automated_message(m):
            return (f"{lead} It's an automated note from {line}. "
                    f"Want me to open it or list more?")
        return f"{lead} The one that stands out: {line}."

    automated = [m for m in messages if _is_automated_message(m)]
    # Actionable = non-automated that looks personal / needs a decision. Prefer
    # approval/invoice/meeting/security cues; otherwise any non-automated sender.
    cued = [
        m for m in messages
        if not _is_automated_message(m)
        and (_APPROVAL_RE.search(_msg_text(m)) or _INVOICE_RE.search(_msg_text(m))
             or _MEETING_RE.search(_msg_text(m)) or _SECURITY_RE.search(_msg_text(m))
             or _FAILED_RE.search(_msg_text(m)))
    ]
    personal = [m for m in messages if not _is_automated_message(m) and m not in cued]
    actionable = cued + personal

    chunks: list[str] = [lead]

    if actionable:
        shown = actionable[:_MAX_ACTIONABLE_HIGHLIGHTS]
        if len(shown) == 1:
            m = shown[0]
            chunks.append(
                f"Worth a look: {_sender_display(m)} — "
                f"{(m.get('subject') or '(no subject)').strip()}."
            )
        else:
            label = "Needs attention" if cued and len(personal) == 0 else "Worth a look"
            bullets = "\n".join(_bullet_line(m) for m in shown)
            extra = len(actionable) - len(shown)
            suffix = f"\n…plus {extra} more from people." if extra > 0 else ""
            chunks.append(f"{label}:\n{bullets}{suffix}")

    if automated:
        senders: list[str] = []
        for m in automated:
            name = _sender_display(m)
            if name not in senders:
                senders.append(name)
        shown_senders = senders[:_MAX_AUTOMATED_SENDERS]
        sender_bit = ", ".join(shown_senders)
        if len(senders) > _MAX_AUTOMATED_SENDERS:
            sender_bit += f", and {len(senders) - _MAX_AUTOMATED_SENDERS} more"
        count = len(automated)
        if not actionable:
            chunks.append(
                f"They're mostly automated notifications"
                f"{f' from {sender_bit}' if sender_bit else ''} "
                f"({count} of {n}) — nothing that looks like it needs a reply."
            )
        else:
            chunks.append(
                f"The other {count} look automated"
                f"{f' (e.g. {sender_bit})' if sender_bit else ''}."
            )

    chunks.append("Want the full list?")
    return "\n\n".join(chunks)


def _deterministic_email_summary(messages: list[dict], question: str = "") -> str:
    if wants_explicit_list(question):
        return _list_email_summary(messages, unread="unread" in (question or "").lower())
    return _summary_first_email(messages, question)


def summarize_email(config, question: str, messages: list[dict]) -> str:
    """Answer-first NL summary of an email result set (LLM, else deterministic).

    Summary-first by default; explicit list/details requests get the full bullet
    list. The structured ``result.messages`` is still returned by the caller so
    the client can render cards either way.
    """
    if not messages:
        return empty_state_email(question)
    # Explicit list requests skip the LLM — the deterministic bullet dump is the
    # contract the user asked for, and an LLM might still summarise.
    if wants_explicit_list(question):
        return _list_email_summary(messages, unread="unread" in (question or "").lower())
    compact = [
        {
            "from": m.get("from") or m.get("sender"),
            "subject": m.get("subject"),
            "date": m.get("date"),
            "has_attachment": bool(m.get("has_attachment") or m.get("attachments")),
            "automated": _is_automated_message(m),
            "actionable": _is_actionable_message(m) and not _is_automated_message(m),
        }
        for m in messages[:10]
    ]
    prompt = f"User asked: {question!r}\n\nEmails (JSON):\n{json.dumps(compact, ensure_ascii=False)}"
    return llm_extractor.summarize(config, _EMAIL_SYSTEM, prompt) or _deterministic_email_summary(
        messages, question
    )


def empty_state_email(message: str) -> str:
    """Friendly empty-state. Gmail is read-only, so NEVER offer to create mail."""
    if "unread" in (message or "").lower():
        return "You don't have any unread emails. You're all caught up."
    return "I couldn't find any emails matching your request. You're all caught up."
