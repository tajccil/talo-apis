"""Explicit email → calendar workflow (PR6 cross-integration).

When the user has an active/selected email and asks to add a deadline or
meeting to the calendar, seed ``create_calendar_event`` from **supported**
fields only (subject → title; never invent date/time/attendees from subject
guesses). Missing critical slots are asked via the existing HITL collect path.
Preserves ``source_email`` on calendar memory / collected for later linking.
"""
from __future__ import annotations

import re
from typing import Any

_ADD_TO_CALENDAR_RE = re.compile(
    r"\b(?:add|put|schedule|book|create)\b.{0,80}\b(?:to\s+(?:my\s+)?calendar|"
    r"calendar\s+event|as\s+(?:an?\s+)?(?:event|meeting|deadline|reminder))\b"
    r"|\b(?:add|put)\s+(?:it|this|that|the\s+(?:email|deadline|meeting))\s+"
    r"(?:on|to)\s+(?:my\s+)?calendar\b"
    r"|\bschedule\s+(?:it|this|that|a\s+meeting|the\s+deadline)\b"
    r"|\badd\s+(?:this\s+)?(?:deadline|meeting)\b",
    re.I,
)

# Subject patterns that look like a meeting invite — still do NOT invent times.
_MEETINGISH_SUBJ_RE = re.compile(
    r"\b(?:meeting|invite|invitation|sync|call|standup|deadline|due)\b",
    re.I,
)


def is_email_to_calendar_ask(message: str) -> bool:
    text = (message or "").strip()
    if not text:
        return False
    return bool(_ADD_TO_CALENDAR_RE.search(text))


def resolve_source_email(
    message: str,
    email_ctx: dict | None,
    *,
    prefer: dict | None = None,
) -> dict | None:
    """Pick the email to link: explicit prefer → ordinal/sender → sole result.

    Never invents an email. Returns None when ambiguous (multiple results and
    no clear reference) so the caller can ask which one.

    Does **not** use ``email_flow.resolve_referenced_email`` wholesale — that
    helper bails on any "calendar"/"meeting" token, which is exactly the verb
    phrase this workflow uses ("add … to my calendar").
    """
    from app.automation import email_flow

    if prefer and prefer.get("message_id"):
        return prefer
    results = (email_ctx or {}).get("results") or []
    if not results:
        return None

    low = (message or "").lower().strip()
    # Ordinal over the displayed list ("the second email").
    idx = email_flow._selected_index(low, len(results))
    if idx is not None:
        return results[idx]

    # "the one from Natalie" / descriptive subject token.
    if email_flow._is_listed_item_sender_ref(message):
        hint = email_flow._remembered_sender_hint(message)
        if hint:
            hit = email_flow._match_remembered_by_sender(hint, results)
            if hit:
                return hit
            tokens = re.findall(r"[a-z0-9]{2,}", hint.lower())
            for r in results:
                hay = f"{r.get('subject') or ''} {r.get('from') or ''}".lower()
                if tokens and any(t in hay for t in tokens):
                    return r

    # Bare "add it/this to calendar" — only auto-pick when exactly one row.
    if len(results) == 1:
        return results[0]
    if re.search(r"\b(?:it|this|that)\b", low) and len(results) > 1:
        return None
    return None


def extract_supported_fields(email: dict | None) -> dict[str, Any]:
    """Only fields we can defend from email metadata — no body guessing.

    - title ← subject (required seed)
    - description ← short attribution note (not claimed body content)
    Never sets startDate / startTime / attendees from subject heuristics.
    """
    if not isinstance(email, dict):
        return {}
    subject = (email.get("subject") or "").strip()
    sender = (email.get("from") or "").strip()
    mid = email.get("message_id") or email.get("id")
    out: dict[str, Any] = {}
    if subject:
        out["title"] = subject[:200]
    # Attribution only — not invented event details.
    bits = []
    if subject:
        bits.append(f"From email: {subject}")
    if sender:
        bits.append(f"Sender: {sender}")
    if bits:
        out["description"] = " · ".join(bits)[:500]
    if mid:
        out["source_email_id"] = str(mid)
        out["source_email"] = {
            "message_id": str(mid),
            "subject": subject or None,
            "from": sender or None,
            "thread_id": email.get("thread_id"),
        }
    return out


def ambiguity_message(email_ctx: dict | None) -> str:
    rows = (email_ctx or {}).get("results") or []
    if not rows:
        return (
            "Which email should I add to your calendar? "
            "Open or select one first, then ask me to schedule it."
        )
    bullets = []
    for i, r in enumerate(rows[:5], 1):
        subj = (r.get("subject") or "(no subject)").strip()
        frm = r.get("from") or "Unknown"
        bullets.append(f"{i}. {frm} — {subj}")
    return (
        "Which email should I add to your calendar?\n"
        + "\n".join(bullets)
        + ("\n…" if len(rows) > 5 else "")
    )


def seed_create_event_state(
    email: dict,
    *,
    calendar_context: dict | None = None,
) -> tuple[dict, dict, str]:
    """Return (collected, calendar_context, ask) for create_calendar_event.

    Always asks for date/time unless already present in collected (they won't
    be — we never invent them). Title comes from subject when present.
    """
    collected = extract_supported_fields(email)
    ctx = dict(calendar_context or {})
    if collected.get("source_email"):
        ctx["source_email"] = collected["source_email"]
    # Meeting-ish subject → still ask when; deadline-ish same.
    if collected.get("title"):
        ask = (
            f"I'll create a calendar event titled \"{collected['title']}\" "
            f"from that email. Which day should it be on?"
        )
    else:
        ask = (
            "I can add that email to your calendar, but it has no subject "
            "I can use as a title. What should I call the event, and which day?"
        )
        # Force title ask by leaving it blank.
        collected.pop("title", None)
    _ = _MEETINGISH_SUBJ_RE  # documents intent; no time invention
    return collected, ctx, ask


def build_collect_envelope(
    *,
    collected: dict,
    calendar_context: dict,
    ask: str,
    referenced=None,
) -> dict:
    """Incomplete create_calendar_event turn — existing HITL continues next."""
    asked = ["startDate"] if collected.get("title") else ["title", "startDate"]
    return {
        "matched": True,
        "complete": False,
        "intent": "create_calendar_event",
        "tool": "calendar_create_event",
        "ask": ask,
        "message": ask,
        "questions": [
            {"field": "startDate", "prompt": "Which day would you like it on?",
             "type": "text", "example": "tomorrow"}
            if collected.get("title") else
            {"field": "title", "prompt": "What shall I call it?",
             "type": "text", "example": "Client meeting"}
        ],
        "collected": collected,
        "state": {
            "intent": "create_calendar_event",
            "collected": collected,
            "asked": asked,
            "calendar_context": calendar_context,
        },
        "referenced_attachment": referenced,
    }
