"""Email section of the full Daily Brief — STRICTLY READ-ONLY.

This module NEVER sends, drafts, labels, or modifies mail. It reads the emails
already synced into :class:`KnowledgeItem` (``item_type == "email"``, from Gmail
and Outlook alike — both normalize to the same shape) and produces a *digest*:
the important, recent messages grouped logically (meeting invitations, approval
requests, invoices, high-priority, action-required, other unread). It never
dumps the whole inbox — only messages that clear an importance bar are shown,
and every group is capped.

Reads ``KnowledgeItem`` only (no live provider call), so it is fast and works
offline; degrades to an empty list when the knowledge base is empty.
"""
from __future__ import annotations

import logging
from datetime import timedelta

from app.models.knowledge_item import KnowledgeItem

log = logging.getLogger(__name__)

_LOOKBACK_DAYS = 7
_MAX_PER_GROUP = 5
_MAX_SCAN = 500
_HIGH_IMPORTANCE = 0.6

# Ordered so the most decision-heavy groups render first. Each group's matcher
# reads ONLY the email's own subject/topics/summary (not its body) — a keyword
# digest, not content mining.
_MEETING_WORDS = ("meeting", "invite", "invitation", "rsvp", "webinar",
                  "calendar invite", "appointment", "call with")
_APPROVAL_WORDS = ("approv", "sign off", "sign-off", "signoff", "authoris",
                   "authoriz", "for your review", "needs your approval",
                   "please review", "awaiting your")
_INVOICE_WORDS = ("invoice", "payment", "receipt", "bill ", "billing",
                  "overdue", "statement", "purchase order", "remittance", "amount due")


def _haystack(item) -> str:
    raw = item.raw or {}
    parts = [item.title or "", raw.get("subject") or "", item.summary or ""]
    parts += list(item.topics or [])
    return " ".join(parts).lower()


def _sender(item) -> str:
    frm = (item.raw or {}).get("from") or {}
    if isinstance(frm, dict):
        return frm.get("name") or frm.get("email") or "someone"
    return str(frm) if frm else "someone"


def _is_unread(item) -> bool:
    return (item.raw or {}).get("is_read") is False


def _is_high_priority(item) -> bool:
    return item.priority == "high" or (item.importance or 0) >= _HIGH_IMPORTANCE


def _needs_action(item) -> bool:
    return bool(item.action_items) or bool(item.follow_up) or bool(item.deadlines)


def _classify(item) -> tuple[str, str] | None:
    """Return (group_key, reason) for the single most salient group this email
    belongs to, or ``None`` if it isn't important enough to surface."""
    hay = _haystack(item)
    if any(w in hay for w in _MEETING_WORDS):
        return "meeting_invitations", "Meeting invitation"
    if any(w in hay for w in _APPROVAL_WORDS):
        return "approvals", "Awaiting your approval"
    if any(w in hay for w in _INVOICE_WORDS):
        return "invoices", "Invoice / payment"
    if _is_high_priority(item):
        return "high_priority", "High priority"
    if _needs_action(item):
        return "action_required", "Needs a reply or action"
    if _is_unread(item):
        return "other_unread", "Unread"
    return None


_GROUP_LABELS = {
    "meeting_invitations": "Meeting invitations",
    "approvals": "Approval requests",
    "invoices": "Invoices & payments",
    "high_priority": "High priority",
    "action_required": "Needs action",
    "other_unread": "Other unread",
}
_GROUP_ORDER = list(_GROUP_LABELS)


def _entry(item, reason: str) -> dict:
    return {
        "title": item.title or (item.raw or {}).get("subject") or "(no subject)",
        "from": _sender(item),
        "received_at": item.item_timestamp.isoformat() if item.item_timestamp else None,
        "priority": item.priority or "normal",
        "unread": _is_unread(item),
        "reason": reason,
        "knowledge_item_id": str(item.id),
    }


def build(user, target) -> list[dict]:
    """Grouped digest of important recent emails for ``target``.

    A list of ``{group, label, count, emails[]}`` for each non-empty group, in a
    fixed priority order. Only messages within the lookback window that clear the
    importance bar appear; each group is capped so the brief never dumps an inbox.
    """
    groups: dict[str, list[dict]] = {}
    lookback = target - timedelta(days=_LOOKBACK_DAYS)
    try:
        items = (
            KnowledgeItem.objects(user_id=str(user.id), item_type="email", is_deleted=False)
            .order_by("-item_timestamp")
            .limit(_MAX_SCAN)
        )
        for item in items:
            item_day = item.item_timestamp.date() if item.item_timestamp else None
            if item_day is None or item_day < lookback:
                continue
            classified = _classify(item)
            if classified is None:
                continue
            key, reason = classified
            bucket = groups.setdefault(key, [])
            if len(bucket) < _MAX_PER_GROUP:
                bucket.append(_entry(item, reason))
    except Exception as exc:  # noqa: BLE001 — the brief must never fail on a section
        log.warning("brief.email: build failed (%s)", type(exc).__name__)
        return []

    return [
        {"group": key, "label": _GROUP_LABELS[key], "count": len(groups[key]), "emails": groups[key]}
        for key in _GROUP_ORDER
        if groups.get(key)
    ]


def counts(email_groups: list[dict]) -> dict:
    total = sum(g["count"] for g in email_groups)
    by_group = {g["group"]: g["count"] for g in email_groups}
    unread = sum(1 for g in email_groups for e in g["emails"] if e.get("unread"))
    return {"total": total, "unread": unread, "by_group": by_group}
