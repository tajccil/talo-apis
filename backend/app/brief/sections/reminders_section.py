"""Reminders section of the full Daily Brief.

This product has no standalone "reminder" record: a *"remind me"* request is
compiled into a short calendar event (see ``automation/calendar_flow.py``), and
the time-bound commitments a user actually wants nudging about are captured as
extracted **deadlines** and **action-item due dates** on :class:`KnowledgeItem`s
(from mail, notes, tasks). This section surfaces those commitments as reminders.

Buckets each reminder relative to the target day — ``missed`` (past & still
open), ``today``, ``upcoming`` — and returns them soonest-first with missed at
the top. Reads ONLY ``KnowledgeItem`` (no live API), so it is fast, works
offline, and degrades to an empty list when the knowledge base is empty.
"""
from __future__ import annotations

import logging
from datetime import date, timedelta

from app.models.knowledge_item import KnowledgeItem
from app.travel import travel_planner  # _parse_dt: tolerant ISO / bare-date parser

log = logging.getLogger(__name__)

# How far back a still-open commitment is worth surfacing as "missed", and how
# far ahead to look for "upcoming" — a brief nudges about the near horizon, not
# every deadline ever recorded.
_MISSED_LOOKBACK_DAYS = 14
_UPCOMING_HORIZON_DAYS = 7
_MAX_REMINDERS = 20

_BUCKET_ORDER = {"missed": 0, "today": 1, "upcoming": 2, "recurring": 3}


def _as_date(value, tz) -> date | None:
    dt = travel_planner._parse_dt(value)
    if dt is not None:
        return dt.astimezone(tz).date()
    if isinstance(value, str) and value.strip():
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def _bucket(due: date, target: date) -> str | None:
    if due == target:
        return "today"
    if due < target:
        return "missed" if due >= target - timedelta(days=_MISSED_LOOKBACK_DAYS) else None
    return "upcoming" if due <= target + timedelta(days=_UPCOMING_HORIZON_DAYS) else None


def _reminder(label: str | None, due: date, bucket: str, item) -> dict:
    return {
        "label": (label or item.title or "Reminder").strip(),
        "due": due.isoformat(),
        "bucket": bucket,
        "source": item.source,
        "recurring": bool((item.raw or {}).get("is_recurring")),
        "knowledge_item_id": str(item.id),
    }


def build(user, tz, target: date) -> list[dict]:
    """Deadline/action-item-derived reminders for ``target``, missed-first."""
    reminders: list[dict] = []
    seen: set[tuple] = set()
    try:
        items = (
            KnowledgeItem.objects(user_id=str(user.id), is_deleted=False)
            .order_by("-item_timestamp")
            .limit(500)
        )
        for item in items:
            # A single item can carry both explicit deadlines and action-item due
            # dates; surface each dated commitment once (deduped by label+date).
            candidates = [(dl.get("label"), dl.get("date")) for dl in (item.deadlines or [])]
            candidates += [(ai.get("text"), ai.get("due")) for ai in (item.action_items or [])]
            for label, raw_due in candidates:
                due = _as_date(raw_due, tz)
                if due is None:
                    continue
                bucket = _bucket(due, target)
                if bucket is None:
                    continue
                key = ((label or item.title or "").strip().lower(), due.isoformat())
                if key in seen:
                    continue
                seen.add(key)
                reminders.append(_reminder(label, due, bucket, item))
    except Exception as exc:  # noqa: BLE001 — the brief must never fail on a section
        log.warning("brief.reminders: build failed (%s)", type(exc).__name__)
        return []

    reminders.sort(key=lambda r: (_BUCKET_ORDER.get(r["bucket"], 9), r["due"]))
    return reminders[:_MAX_REMINDERS]


def counts(reminders: list[dict]) -> dict:
    out = {"total": len(reminders), "missed": 0, "today": 0, "upcoming": 0, "recurring": 0}
    for r in reminders:
        out[r["bucket"]] = out.get(r["bucket"], 0) + 1
        if r.get("recurring"):
            out["recurring"] += 1
    return out
