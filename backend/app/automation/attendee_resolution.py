"""Attendee name -> email confirmation for meeting/event invites.

A bare name ("invite Taj", "book a meeting with Taj") is resolved via
``sender_resolution_service.resolve_person_candidates`` -- but unlike mail
search's OR-broadening (every plausible sender gets searched, no one asked
about), an invite always needs a definite answer: even one exact match is
confirmed before the invite actually goes out, because inviting the wrong
person to a real meeting is a much worse mistake than a search returning one
extra email. This module owns that confirmation micro-turn; collect_service.py
wires it in exactly the way it already wires ``pending_conflict``/
``pending_provider`` -- a small dict stashed on ``calendar_context``, resolved
on the next turn before normal field extraction runs.
"""
from __future__ import annotations

import re

from app.automation import slot_filler
from app.services.sender_resolution_service import resolve_person_candidates

NEEDS_CONFIRM = "needs_confirm"  # 1+ candidates -- must confirm/pick before use
NEEDS_EMAIL = "needs_email"      # zero candidates -- ask for a literal address

_AFFIRM_RE = re.compile(
    r"^(?:yes|y|yeah|yep|yup|correct|right|that'?s (?:him|her|them|it)|"
    r"sure|ok|okay|go ahead|proceed)[\s.!]*$",
    re.I,
)


def _flatten(candidates: list[dict]) -> list[dict]:
    """One row per (name, email) -- a Person can carry more than one address,
    and the user picks a specific address, so numbering must be per-address,
    not per-person."""
    seen: set[str] = set()
    rows = []
    for c in candidates:
        for email in c.get("emails") or []:
            key = email.lower()
            if key in seen:
                continue
            seen.add(key)
            rows.append({"name": c.get("name") or email, "email": email})
    return rows


def resolve_hint(user, hint: str) -> dict:
    """``{"status": NEEDS_CONFIRM, "candidates": [{"name","email"}, ...]}`` or
    ``{"status": NEEDS_EMAIL}``."""
    candidates = _flatten(resolve_person_candidates(user, hint))
    if candidates:
        return {"status": NEEDS_CONFIRM, "candidates": candidates}
    return {"status": NEEDS_EMAIL}


def build_prompt(hint: str, candidates: list[dict]) -> str:
    if len(candidates) == 1:
        c = candidates[0]
        return f'I found {c["email"]} for "{hint}" — is this who you meant? (yes/no)'
    lines = [f'{i}. {c["email"]}' for i, c in enumerate(candidates, start=1)]
    return (
        f'I found a few people matching "{hint}":\n' + "\n".join(lines) +
        "\n\nWhich one did you mean? Reply with a number, or type their email address."
    )


def interpret_reply(message: str, pending: dict) -> dict:
    """``{"action": "confirm"|"reject"|"select"|"typed_email"|"unclear", "email": str|None}``."""
    text = (message or "").strip()
    candidates = pending.get("candidates") or []
    emails = slot_filler.find_emails(text)
    if emails:
        return {"action": "typed_email", "email": emails[0]}
    if text.isdigit():
        idx = int(text) - 1
        if 0 <= idx < len(candidates):
            return {"action": "select", "email": candidates[idx]["email"]}
        return {"action": "unclear", "email": None}
    if len(candidates) == 1:
        if _AFFIRM_RE.match(text) or slot_filler.is_affirmation(text):
            return {"action": "confirm", "email": candidates[0]["email"]}
        if slot_filler.is_decline(text):
            return {"action": "reject", "email": None}
    return {"action": "unclear", "email": None}
