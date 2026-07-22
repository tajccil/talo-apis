"""Upcoming school-term reminders (US-E8-API-2).

Shared, read-only logic for surfacing the term dates confirmed in US-E8-API-1: the
Daily Brief's ``termReminders`` field and the ``term_date`` suggestion rule both
call :func:`upcoming_term_reminders` so they read term dates the exact same way —
one window constant, one deterministic order, no duplicated math.

Reads ``FamilyMember`` directly (term dates aren't part of ``brief_context`` — the
same allowance ``gift_reminder`` uses for birthdays), scoped to the owning user and
excluding soft-deleted members. Writes nothing.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from app.models.family_member import FamilyMember

# How far ahead a term start/end counts as "upcoming". A named constant (not a
# magic number) shared by the brief and the rule so they never drift apart.
TERM_REMINDER_WINDOW_DAYS = 14


def _as_date(value):
    """A ``TermDate`` boundary (stored as a ``DateTimeField``) as a plain calendar
    ``date`` for windowing; ``None`` stays ``None``."""
    if isinstance(value, datetime):
        return value.date()
    return value


def upcoming_term_reminders(user, today: date) -> list[dict]:
    """Every child's term dates with a start or end within the next
    ``TERM_REMINDER_WINDOW_DAYS`` days, in a fully deterministic order.

    One entry **per upcoming term date** (never merged). ``days_until`` is the
    day-delta to the **earliest qualifying boundary** (the start when it is in the
    window, otherwise the end of a term already in progress) — always ``>= 0``.

    The result is sorted by a total-order tuple key so it is byte-identical across
    repeated executions regardless of document return order:
    ``(days_until, start_date, end_date, child_name.casefold(), child_name, label,
    family_member_id)`` — the last (unique) key guarantees no residual ties.
    Returns ``[]`` when nothing is upcoming.
    """
    window_end = today + timedelta(days=TERM_REMINDER_WINDOW_DAYS)
    rows: list[dict] = []
    for member in FamilyMember.objects(user_id=str(user.id), deleted_at=None):
        fmid = str(member.id)
        child_name = member.name or ""
        for term in (member.term_dates or []):
            start = _as_date(term.start_date)
            end = _as_date(term.end_date)
            if start is None or end is None:
                continue
            # A boundary qualifies only if it falls within [today, today+window].
            qualifying = [d for d in (start, end) if today <= d <= window_end]
            if not qualifying:
                continue
            rows.append({
                "family_member_id": fmid,
                "child_name": child_name,
                "label": term.label,
                "start_date": start.isoformat(),
                "end_date": end.isoformat(),
                # Earliest qualifying boundary (start <= end, so start when it
                # qualifies, else the end of an in-progress term).
                "days_until": (min(qualifying) - today).days,
            })

    rows.sort(key=lambda r: (
        r["days_until"],
        r["start_date"],
        r["end_date"],
        (r["child_name"] or "").casefold(),
        r["child_name"] or "",
        r["label"] or "",
        r["family_member_id"],
    ))
    return rows
