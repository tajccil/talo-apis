"""Knowledge-sourced sections of the Daily Brief — the proactive-assistant
payoff of the knowledge base. Reads ONLY :class:`KnowledgeItem` (no live API
calls), so it's fast and works offline, mirroring ``brief_service``'s
additive-enrichment style.

Produces:
- ``unanswered_emails`` — recent, unread, important inbound mail.
- ``deadlines`` — extracted deadlines/action-item due dates in the next N days.
- ``follow_ups`` — items whose extraction flagged a follow-up.
- ``suggestions`` — proactive one-liners phrased from the above.

Kept free of Flask/HTTP concerns (timezone + reference date passed in) so it is
unit-testable without a request context.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

from app.models.knowledge_item import KnowledgeItem

log = logging.getLogger(__name__)

_LOOKBACK_DAYS = 7
_DEADLINE_HORIZON_DAYS = 7
_MAX_PER_SECTION = 5


def _as_date(value) -> date | None:
    if isinstance(value, str) and value.strip():
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def build_knowledge_brief(user, target: date, *, now: datetime | None = None) -> dict:
    """Assemble the knowledge sections for ``target``. Never raises — returns
    empty sections on any failure."""
    out = {"unanswered_emails": [], "deadlines": [], "follow_ups": [], "suggestions": []}
    try:
        _build(user, target, out)
    except Exception as exc:  # noqa: BLE001 — the brief must never fail on enrichment
        log.warning("knowledge_brief: build failed (%s)", exc)
    return out


def _build(user, target: date, out: dict) -> None:
    user_id = str(user.id)
    lookback = target - timedelta(days=_LOOKBACK_DAYS)
    horizon = target + timedelta(days=_DEADLINE_HORIZON_DAYS)

    items = (
        KnowledgeItem.objects(user_id=user_id, is_deleted=False)
        .order_by("-item_timestamp")
        .limit(500)
    )

    for item in items:
        raw = item.raw or {}
        item_day = item.item_timestamp.date() if item.item_timestamp else None

        # Unanswered: recent, unread, important inbound email.
        if (
            item.item_type == "email"
            and raw.get("is_read") is False
            and (item.priority == "high" or (item.importance or 0) >= 0.6)
            and item_day and item_day >= lookback
            and len(out["unanswered_emails"]) < _MAX_PER_SECTION
        ):
            sender = (raw.get("from") or {}).get("name") or (raw.get("from") or {}).get("email") or "someone"
            out["unanswered_emails"].append({
                "title": item.title, "from": sender,
                "knowledge_item_id": str(item.id),
            })

        # Deadlines within the horizon (from extracted deadlines + action items).
        for dl in (item.deadlines or []):
            d = _as_date(dl.get("date"))
            if d and target <= d <= horizon and len(out["deadlines"]) < _MAX_PER_SECTION:
                out["deadlines"].append({"label": dl.get("label") or item.title, "date": d.isoformat(),
                                         "source": item.source})
        for ai in (item.action_items or []):
            d = _as_date(ai.get("due"))
            if d and target <= d <= horizon and len(out["deadlines"]) < _MAX_PER_SECTION:
                out["deadlines"].append({"label": ai.get("text") or item.title, "date": d.isoformat(),
                                         "source": item.source})

        # Follow-ups the extractor flagged.
        if item.follow_up and item_day and item_day >= lookback and len(out["follow_ups"]) < _MAX_PER_SECTION:
            out["follow_ups"].append({"title": item.title, "follow_up": item.follow_up,
                                      "knowledge_item_id": str(item.id)})

    out["suggestions"] = _suggestions(out)


def _suggestions(sections: dict) -> list[str]:
    tips = []
    n_unanswered = len(sections["unanswered_emails"])
    if n_unanswered:
        tips.append(
            f"You have {n_unanswered} important email{'s' if n_unanswered > 1 else ''} still awaiting a reply."
        )
    if sections["deadlines"]:
        nearest = min(sections["deadlines"], key=lambda d: d["date"])
        tips.append(f"Deadline coming up: {nearest['label']} on {nearest['date']}.")
    if sections["follow_ups"]:
        tips.append(f"{len(sections['follow_ups'])} item(s) need a follow-up.")
    return tips
