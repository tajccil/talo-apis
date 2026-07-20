"""School term-date reminders (US-E8-API-2).

Fires when a child has a school term starting (or an in-progress term ending)
within the reminder window, so the parent can plan the school run / childcare.
Reads the ``term_dates`` field US-E8-API-1 added to ``FamilyMember`` via the shared
:func:`app.brief.term_reminders.upcoming_term_reminders`, so the rule and the Daily
Brief's ``termReminders`` use the same window and ordering. Returns a single
candidate (the soonest upcoming term) or ``None``; the engine still enforces the
"one suggestion" cap — this rule only ever contributes a candidate.
"""
from __future__ import annotations

from datetime import date

from app.automation.suggestion_rules.base import SuggestionRule
from app.brief import term_reminders


def _today(brief_context: dict) -> date:
    raw = brief_context.get("date")
    if isinstance(raw, str):
        try:
            return date.fromisoformat(raw)
        except ValueError:
            pass
    return date.today()


class TermDateRule(SuggestionRule):
    name = "term_date"

    def evaluate(self, user, brief_context: dict):
        upcoming = term_reminders.upcoming_term_reminders(user, _today(brief_context))
        if not upcoming:
            return None
        # `upcoming` is sorted soonest-first, so [0] is deterministically the term
        # to surface.
        soonest = upcoming[0]
        days = soonest["days_until"]
        when = "starts today" if days == 0 else f"starts in {days} day{'s' if days != 1 else ''}"
        return self.candidate(
            user,
            title="Upcoming school term",
            short_message=f"{soonest['child_name']}'s {soonest['label']} {when} — plan the school run.",
            priority=5,
            metadata={
                "family_member_id": soonest["family_member_id"],
                "label": soonest["label"],
                "start_date": soonest["start_date"],
                "end_date": soonest["end_date"],
                "days_until": days,
            },
        )
