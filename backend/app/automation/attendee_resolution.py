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


# Ordinal WORDS for picking from the numbered list ("the second one", "use the
# third"). Deliberately excludes bare "one"/"two" — "the second ONE" must resolve
# to 2, not 1.
_ORDINAL_WORDS = {
    "first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2,
    "fourth": 3, "4th": 3, "fifth": 4, "5th": 4,
}
# Filler tokens that never distinguish one candidate address from another, so
# "use the gmail one" keys on "gmail" (a real substring of an address) not "use".
_PICK_STOPWORDS = {
    "use", "the", "that", "this", "one", "ones", "pick", "choose", "select",
    "go", "with", "add", "him", "her", "them", "email", "e-mail", "mail",
    "address", "please", "yes", "his", "hers", "account", "and", "second",
    "first", "third", "fourth", "fifth", "last", "for",
}


# A reply that opens with an affirmative word, or explicitly says to add the
# person, confirms a single candidate even with trailing words ("yes add him",
# "sure, go ahead", "add him").
_LOOSE_AFFIRM_RE = re.compile(
    r"^\s*(?:yes|yeah|yep|yup|sure|ok|okay|correct|right|go|please)\b", re.I,
)
_ADD_PRONOUN_RE = re.compile(r"\b(?:add|include|invite|use)\s+(?:him|her|them|it|that|this)\b", re.I)


def _pick_index(text: str, candidates: list[dict]) -> int | None:
    """A pick from the numbered candidate list by ordinal WORD ("the second
    one"), "the last one", or a distinguishing keyword in the address itself
    ("use the gmail one", "the work address") — a 0-based index or ``None``."""
    low = (text or "").lower()
    if re.search(r"\b(?:last|latest)\b", low):
        return len(candidates) - 1 if candidates else None
    for word, idx in _ORDINAL_WORDS.items():
        if re.search(rf"\b{re.escape(word)}\b", low) and idx < len(candidates):
            return idx
    tokens = [t for t in re.findall(r"[a-z0-9]+", low) if len(t) >= 3 and t not in _PICK_STOPWORDS]
    for idx, cand in enumerate(candidates):
        hay = (cand.get("email") or "").lower()
        if any(t in hay for t in tokens):
            return idx
    return None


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
    # An ordinal word / keyword pick ("the second one", "use the Gmail") over a
    # multi-candidate list. Only when there's more than one to choose between —
    # with a single candidate a bare word is a yes/no, handled below.
    if len(candidates) > 1:
        idx = _pick_index(text, candidates)
        if idx is not None:
            return {"action": "select", "email": candidates[idx]["email"]}
    if len(candidates) == 1:
        # Affirmatives are checked BEFORE decline: is_decline has false positives
        # on some affirmatives ("go ahead", "proceed"), so an explicit yes/add must
        # win first. Accept the natural affirmatives users actually type ("yes add
        # him", "add him", "use that one", "sure"), not just a bare "yes".
        if (
            _AFFIRM_RE.match(text) or slot_filler.is_affirmation(text)
            or _LOOSE_AFFIRM_RE.match(text) or _ADD_PRONOUN_RE.search(text)
            or _pick_index(text, candidates) == 0
        ):
            return {"action": "confirm", "email": candidates[0]["email"]}
        if slot_filler.is_decline(text):
            return {"action": "reject", "email": None}
    return {"action": "unclear", "email": None}
