"""term_date suggestion rule (US-E8-API-2).

The rule fires when a child has an upcoming school term (via the shared
`term_reminders` helper) and returns a single candidate built from the soonest
one, else `None`. Reads a hand-built `brief_context={"date": ...}`, mirroring the
other rule tests.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.automation.suggestion_rules.term_date import TermDateRule
from app.models.family_member import FamilyMember, TermDate


@pytest.fixture()
def user(make_user):
    return make_user(email="parent@example.com")


def _dt(iso: str) -> datetime:
    return datetime.strptime(iso, "%Y-%m-%d").replace(tzinfo=timezone.utc)


def _member(user, name, terms, deleted=False):
    m = FamilyMember(user_id=str(user.id), name=name)
    m.term_dates = [TermDate(label=l, start_date=_dt(s), end_date=_dt(e)) for l, s, e in terms]
    if deleted:
        m.deleted_at = _dt("2026-07-01")
    return m.save()


def test_fires_when_term_starts_soon(user):
    member = _member(user, "Jamie", [("Autumn Term", "2026-07-25", "2026-10-23")])
    result = TermDateRule().evaluate(user, {"date": "2026-07-20"})
    assert result is not None
    assert result.source == "term_date"
    assert "Jamie" in result.short_message and "Autumn Term" in result.short_message
    assert result.metadata["family_member_id"] == str(member.id)
    assert result.metadata["days_until"] == 5


def test_no_candidate_when_no_upcoming_dates(user):
    _member(user, "Jamie", [("Autumn Term", "2026-09-01", "2026-10-23")])  # outside 14-day window
    assert TermDateRule().evaluate(user, {"date": "2026-07-20"}) is None


def test_no_candidate_when_no_family_members(user):
    assert TermDateRule().evaluate(user, {"date": "2026-07-20"}) is None


def test_no_candidate_when_term_already_past(user):
    _member(user, "Jamie", [("Summer Half Term", "2026-07-01", "2026-07-10")])
    assert TermDateRule().evaluate(user, {"date": "2026-07-20"}) is None


def test_ignores_soft_deleted_child(user):
    _member(user, "Gone", [("Autumn Term", "2026-07-25", "2026-10-23")], deleted=True)
    assert TermDateRule().evaluate(user, {"date": "2026-07-20"}) is None


def test_uses_the_soonest_term_when_several_upcoming(user):
    _member(user, "Jamie", [("Autumn Term", "2026-07-27", "2026-10-23")])   # +7
    _member(user, "Alex", [("Inset Day", "2026-07-22", "2026-07-22")])       # +2 -> soonest
    result = TermDateRule().evaluate(user, {"date": "2026-07-20"})
    assert result.metadata["days_until"] == 2
    assert "Alex" in result.short_message and "Inset Day" in result.short_message


def test_term_starting_today_reads_starts_today(user):
    _member(user, "Jamie", [("Term", "2026-07-20", "2026-08-01")])
    result = TermDateRule().evaluate(user, {"date": "2026-07-20"})
    assert result.metadata["days_until"] == 0
    assert "starts today" in result.short_message
