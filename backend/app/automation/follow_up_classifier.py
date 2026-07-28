"""Deterministic follow-up intent classifier (PR3).

Categories (exactly nine):
  retrieval | analysis | refinement | selection | inspection | action |
  correction | integration_switch | unrelated

Rules-first; never sole-gated on an LLM. Used when
``CONTEXT_AWARE_TOOL_ROUTING_V2`` is on. Shadow mode
(``CONTEXT_ROUTING_SHADOW``) logs disagreement vs the legacy route without
executing an alternate tool path.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Literal

from app.automation import email_flow

log = logging.getLogger("app.automation.follow_up_classifier")

FollowUpIntent = Literal[
    "retrieval",
    "analysis",
    "refinement",
    "selection",
    "inspection",
    "action",
    "correction",
    "integration_switch",
    "unrelated",
]

_CATEGORIES: tuple[FollowUpIntent, ...] = (
    "retrieval",
    "analysis",
    "refinement",
    "selection",
    "inspection",
    "action",
    "correction",
    "integration_switch",
    "unrelated",
)

_INTEGRATION_SWITCH_RE = re.compile(
    r"\b(?:actually|instead)\b.{0,40}\b(?:check|look\s+at|use|switch\s+to)\b"
    r".{0,40}\b(?:calendar|emails?|mails?|tasks?|contacts?|linkedin)\b"
    r"|\b(?:check|look\s+at|use)\s+(?:my\s+)?(?:calendar|emails?|tasks?|contacts?)\s+instead\b"
    r"|\bswitch\s+to\s+(?:my\s+)?(?:calendar|emails?|tasks?|contacts?)\b"
    # Wrong-domain correction after calendar listed events for a tasks ask.
    r"|\b(?:asking\s+about|i\s+(?:meant|mean)|meant)\s+(?:tasks?|to-?dos?)\b"
    r"|\b(?:these|those)\s+are\s+events?\b.{0,60}\b(?:tasks?|to-?dos?)\b"
    r"|\bnot\s+(?:events?|meetings?)\b.{0,40}\b(?:tasks?|to-?dos?)\b",
    re.I,
)

_TASK_SOURCE_RE = re.compile(r"\b(?:tasks?|to-?dos?)\b", re.I)

_SELECTION_RE = re.compile(
    r"\b(?:open|show|pick|select|choose|use)\s+"
    r"(?:the\s+)?(?:first|second|third|fourth|fifth|last|\d+(?:st|nd|rd|th)?|"
    r"one\s+from|email\s+from)\b"
    r"|\bthe\s+(?:first|second|third|fourth|fifth|last|\d+(?:st|nd|rd|th)?)\s+"
    r"(?:one|email|mail|message|event|meeting|task|contact)\b"
    r"|\bthe\s+one\s+from\b"
    r"|\bthose\s+first\s+three\b",
    re.I,
)

_INSPECTION_RE = re.compile(
    r"\b(?:open|read|show|check)\s+(?:it|that|this|the\s+(?:email|mail|message|body))\b"
    r"|\b(?:what(?:'s|\s+is)\s+in|body|attachments?|full\s+(?:email|message))\b"
    r"|\bsummar(?:ize|ise)\s+it\b",
    re.I,
)

_ACTION_RE = re.compile(
    r"\b(?:add|put|schedule|create|book)\b.{0,60}\b(?:calendar|event|meeting|reminder)\b"
    r"|\b(?:mark|complete|done|delete|cancel|update|move|reschedule)\b"
    r"|\badd\s+(?:it|this|that)\s+to\s+(?:my\s+)?calendar\b"
    r"|\bset\s+(?:a\s+)?reminder\b",
    re.I,
)

_RETRIEVAL_RE = re.compile(
    r"\b(?:search|find|look\s+up|look\s+for|show\s+me|list|get)\b"
    r".{0,40}\b(?:(?:e-?)?mails?|emails?|messages?|events?|meetings?|"
    r"tasks?|contacts?|unread)\b"
    r"|\bunread\s+(?:e-?)?mails?\b"
    r"|\bmy\s+(?:schedule|calendar|inbox|tasks?|contacts?)\b"
    r"|\btoday'?s\s+(?:meetings?|events?|schedule)\b"
    r"|\btomorrow'?s\s+(?:meetings?|events?|tasks?)\b",
    re.I,
)


@dataclass(frozen=True)
class FollowUpDecision:
    intent: FollowUpIntent
    reason: str
    source_hint: str | None = None

    def to_dict(self) -> dict:
        return {
            "intent": self.intent,
            "reason": self.reason,
            "sourceHint": self.source_hint,
        }


def classify(
    message: str,
    *,
    active_source: str | None = None,
    has_active_result_set: bool = False,
) -> FollowUpDecision:
    """Classify one user turn. Deterministic; never raises."""
    text = (message or "").strip()
    if not text:
        return FollowUpDecision("unrelated", "empty")

    if _INTEGRATION_SWITCH_RE.search(text):
        source = "tasks" if _TASK_SOURCE_RE.search(text) else active_source
        return FollowUpDecision("integration_switch", "explicit_switch_phrase", source)

    if email_flow.is_email_list_correction(text):
        return FollowUpDecision("correction", "email_list_correction", "gmail")

    if email_flow.is_email_cache_refinement(text):
        return FollowUpDecision("refinement", "email_cache_refinement", "gmail")

    if email_flow.is_show_more_emails(text):
        return FollowUpDecision("refinement", "show_more_pagination", "gmail")

    if email_flow.is_analytical_email_followup(text):
        return FollowUpDecision("analysis", "analytical_email_followup", "gmail")

    if _ACTION_RE.search(text):
        return FollowUpDecision("action", "action_verb", active_source)

    if _SELECTION_RE.search(text):
        return FollowUpDecision(
            "selection",
            "ordinal_or_descriptive_pick",
            active_source if has_active_result_set else None,
        )

    if _INSPECTION_RE.search(text) and has_active_result_set:
        return FollowUpDecision("inspection", "open_or_body_ask", active_source)

    if _RETRIEVAL_RE.search(text):
        return FollowUpDecision("retrieval", "new_retrieval_criteria")

    if has_active_result_set and re.search(
        r"\b(?:which|what|priorit|summar|urgent|conflict|free\s+time|can\s+(?:i\s+)?skip)\b",
        text,
        re.I,
    ):
        return FollowUpDecision("analysis", "generic_analysis_over_active_set", active_source)

    return FollowUpDecision("unrelated", "no_rule_matched", active_source)


def legacy_route_label(
    *,
    used_email_cache: bool = False,
    tool: str | None = None,
    reply: str | None = None,
) -> str:
    """Coarse legacy-path label for shadow compare."""
    if used_email_cache:
        return "email_cache_followup"
    if tool:
        return f"tool:{tool}"
    if reply:
        return f"reply:{reply}"
    return "unknown"


def shadow_compare(
    decision: FollowUpDecision,
    legacy_label: str,
    *,
    config=None,
) -> None:
    """Log disagreement when CONTEXT_ROUTING_SHADOW is on. Never raises."""
    try:
        from app.automation.conversation_state import routing_v2_enabled
        if config is None:
            enabled = False
            try:
                from flask import current_app, has_app_context
                if has_app_context():
                    enabled = bool(current_app.config.get("CONTEXT_ROUTING_SHADOW", False))
            except Exception:  # noqa: BLE001
                enabled = False
        else:
            enabled = bool(config.get("CONTEXT_ROUTING_SHADOW", False))
        if not enabled:
            return
        # Only log when V2 is conceptually relevant or always when shadow on —
        # shadow is independent so taj-dev can compare before flipping V2.
        _ = routing_v2_enabled(config)
        log.info(
            "context_routing_shadow classifier=%s reason=%s legacy=%s agree=%s",
            decision.intent,
            decision.reason,
            legacy_label,
            _intents_agree(decision.intent, legacy_label),
        )
    except Exception:  # noqa: BLE001
        pass


def _intents_agree(classifier: FollowUpIntent, legacy: str) -> bool:
    legacy_l = (legacy or "").lower()
    if classifier == "analysis" and "email_cache" in legacy_l:
        return True
    if classifier == "refinement" and "email_cache" in legacy_l:
        return True
    if classifier == "correction" and "email_cache" in legacy_l:
        return True
    if classifier == "retrieval" and legacy_l.startswith("tool:"):
        return True
    if classifier == "action" and any(
        x in legacy_l for x in ("calendar", "task", "contact", "meet")
    ):
        return True
    if classifier == "unrelated" and legacy_l in ("unknown", "reply:offtopic"):
        return True
    return False


def all_categories() -> tuple[FollowUpIntent, ...]:
    return _CATEGORIES
