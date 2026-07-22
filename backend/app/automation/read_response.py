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


def summarize_email(config, question: str, messages: list[dict]) -> str:
    """Answer-first NL summary of an email result set (LLM, else deterministic)."""
    if not messages:
        return empty_state_email(question)
    compact = [
        {"from": m.get("from") or m.get("sender"), "subject": m.get("subject"),
         "date": m.get("date"),
         "has_attachment": bool(m.get("has_attachment") or m.get("attachments"))}
        for m in messages[:10]
    ]
    prompt = f"User asked: {question!r}\n\nEmails (JSON):\n{json.dumps(compact, ensure_ascii=False)}"
    return llm_extractor.summarize(config, _EMAIL_SYSTEM, prompt) or _deterministic_email_summary(messages)


def empty_state_email(message: str) -> str:
    """Friendly empty-state. Gmail is read-only, so NEVER offer to create mail."""
    if "unread" in (message or "").lower():
        return "You don't have any unread emails. You're all caught up."
    return "I couldn't find any emails matching your request. You're all caught up."
