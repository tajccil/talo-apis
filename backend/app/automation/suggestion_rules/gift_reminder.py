"""Birthday minus 7 days (US-E4-API-3).

Queries ``FamilyMember`` directly (birthdays aren't part of the brief
envelope) rather than a live connector — ``date_of_birth`` is exactly the
field ``app/models/family_member.py`` already documents as driving this rule
(US-E2-API-1).
"""
from __future__ import annotations

from datetime import date, timedelta

from app.automation.suggestion_rules.base import SuggestionRule
from app.models.family_member import FamilyMember

_LEAD_DAYS = 7


def _today(brief_context: dict) -> date:
    raw = brief_context.get("date")
    if isinstance(raw, str):
        try:
            return date.fromisoformat(raw)
        except ValueError:
            pass
    return date.today()


class GiftReminderRule(SuggestionRule):
    name = "gift_reminder"

    def evaluate(self, user, brief_context: dict):
        target = _today(brief_context) + timedelta(days=_LEAD_DAYS)
        members = FamilyMember.objects(
            user_id=str(user.id), date_of_birth__ne=None, deleted_at=None,
        )
        for member in members:
            dob = member.date_of_birth
            if dob is None:
                continue
            if (dob.month, dob.day) == (target.month, target.day):
                return self.candidate(
                    user, title="Upcoming birthday",
                    short_message=f"{member.name}'s birthday is in {_LEAD_DAYS} days — plan a gift.",
                    priority=7, metadata={"family_member_id": str(member.id)},
                )
        return None
