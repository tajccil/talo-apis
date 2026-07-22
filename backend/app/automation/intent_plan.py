"""Confidence-ranked intent planning for the collect pipeline.

Replaces first-match keyword routing with scored candidates so the assistant
can:

* pick the strongest domain (Contacts / Email / Calendar / Overview / …)
* ask a clarification when the ask is genuinely ambiguous ("what do I have")
* fall through to the next candidate when the top path is unavailable

Deterministic and dependency-light — scores are explicit weights, not an LLM.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.automation import calendar_flow, daily_overview, domain_router

# Sentinel tool/intent: ask which domain the user means.
CLARIFY_DOMAIN = "clarify_domain"

CLARIFY_DOMAIN_MESSAGE = (
    "Would you like your calendar, emails, contacts, tasks, or something else?"
)

# Bare inventory ask with no domain and no day cue — too ambiguous for overview.
_BARE_INVENTORY_RE = re.compile(
    r"^\s*(?:hey[,.\s]+|hi[,.\s]+|hello[,.\s]+)?"
    r"(?:please\s+|can you\s+|could you\s+)?"
    r"(?:what\s+do\s+i\s+have"
    r"|what\s+do\s+we\s+have"
    r"|what(?:'s|\s+is)\s+on\s*(?:my\s+)?(?:plate)?)"
    r"\s*\??\s*$",
    re.I,
)

_DAY_CUE_RE = re.compile(
    r"\b(today|tonight|tomorrow|yesterday|monday|tuesday|wednesday|thursday|"
    r"friday|saturday|sunday|this\s+week|next\s+week|on\s+the\s+\d)\b",
    re.I,
)


@dataclass
class IntentCandidate:
    """One scored routing option."""
    name: str
    tool: str | None
    score: float
    reason: str


@dataclass
class IntentPlan:
    """Ranked intents for one user message."""
    message: str
    candidates: list[IntentCandidate] = field(default_factory=list)
    selected: IntentCandidate | None = None
    clarify: bool = False

    @property
    def tool(self) -> str | None:
        if self.clarify:
            return CLARIFY_DOMAIN
        return self.selected.tool if self.selected else None


def is_bare_inventory_ask(message: str) -> bool:
    """True when the user asks 'what do I have' with no domain and no day."""
    text = (message or "").strip()
    if not text or not _BARE_INVENTORY_RE.match(text):
        return False
    if _DAY_CUE_RE.search(text):
        return False
    if domain_router.classify(text) is not None:
        return False
    if any(w in text.lower() for w in daily_overview._CALENDAR_SCOPE
           + daily_overview._TASK_SCOPE
           + daily_overview._CONTACTS_SCOPE
           + daily_overview._MAIL_SCOPE):
        return False
    return True


def rank(message: str) -> IntentPlan:
    """Score domain/intent candidates for ``message`` (no tool I/O)."""
    plan = IntentPlan(message=message or "")
    low = message or ""
    if not low.strip():
        return plan

    if is_bare_inventory_ask(low):
        plan.candidates.append(IntentCandidate(
            CLARIFY_DOMAIN, CLARIFY_DOMAIN, 1.0,
            "bare inventory ask with no domain or day",
        ))
        plan.selected = plan.candidates[0]
        plan.clarify = True
        return plan

    domain = domain_router.classify(low)
    if domain == domain_router.CONTACTS:
        plan.candidates.append(IntentCandidate(
            "contacts", None, 0.95, "domain_router.contacts",
        ))
    elif domain == domain_router.EMAIL:
        plan.candidates.append(IntentCandidate(
            "email", None, 0.95, "domain_router.email",
        ))

    if daily_overview.is_overview_request(low):
        plan.candidates.append(IntentCandidate(
            "daily_overview", "daily_overview", 0.85, "daily_overview cue",
        ))

    cal = calendar_flow.classify_calendar_intent(low)
    if cal:
        plan.candidates.append(IntentCandidate(
            "calendar", cal, 0.80, f"calendar_flow:{cal}",
        ))

    plan.candidates.sort(key=lambda c: c.score, reverse=True)
    if plan.candidates:
        plan.selected = plan.candidates[0]
    return plan


def as_debug(plan: IntentPlan) -> dict:
    """JSON-serialisable snapshot for structured pipeline logs."""
    return {
        "message": plan.message[:200],
        "clarify": plan.clarify,
        "selected": (
            {"name": plan.selected.name, "tool": plan.selected.tool,
             "score": plan.selected.score, "reason": plan.selected.reason}
            if plan.selected else None
        ),
        "candidates": [
            {"name": c.name, "tool": c.tool, "score": c.score, "reason": c.reason}
            for c in plan.candidates
        ],
    }
