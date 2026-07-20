"""Unit tests for the shared term-reminder helper (US-E8-API-2).

Focus: the window, the `days_until` rule (earliest qualifying boundary), one entry
per upcoming term, and a **fully deterministic** total order that does not depend on
document/insert order. All tests pass a fixed `today`, so nothing depends on the
wall clock.
"""
from __future__ import annotations

from datetime import date, datetime, timezone

from app.brief import term_reminders
from app.brief.term_reminders import upcoming_term_reminders
from app.models.family_member import FamilyMember, TermDate

TODAY = date(2026, 7, 20)


def _dt(iso: str) -> datetime:
    return datetime.strptime(iso, "%Y-%m-%d").replace(tzinfo=timezone.utc)


def _member(user, name, terms, deleted=False):
    """terms: list of (label, start_iso, end_iso)."""
    m = FamilyMember(user_id=str(user.id), name=name)
    m.term_dates = [TermDate(label=l, start_date=_dt(s), end_date=_dt(e)) for l, s, e in terms]
    if deleted:
        m.deleted_at = _dt("2026-07-01")
    return m.save()


# --------------------------------- window ---------------------------------- #

def test_in_window_term_appears_with_days_until(app, make_user):
    user = make_user()
    _member(user, "Jamie", [("Autumn Term", "2026-07-25", "2026-10-23")])
    out = upcoming_term_reminders(user, TODAY)
    assert len(out) == 1
    assert out[0] == {
        "family_member_id": str(FamilyMember.objects.first().id),
        "child_name": "Jamie", "label": "Autumn Term",
        "start_date": "2026-07-25", "end_date": "2026-10-23", "days_until": 5,
    }


def test_term_entirely_outside_window_is_excluded(app, make_user):
    user = make_user()
    _member(user, "Jamie", [("Autumn Term", "2026-09-01", "2026-10-23")])
    assert upcoming_term_reminders(user, TODAY) == []


def test_term_already_past_is_excluded(app, make_user):
    user = make_user()
    _member(user, "Jamie", [("Summer Half Term", "2026-07-01", "2026-07-10")])
    assert upcoming_term_reminders(user, TODAY) == []


def test_term_starting_today_is_included_with_zero_days(app, make_user):
    user = make_user()
    _member(user, "Jamie", [("Term", "2026-07-20", "2026-08-01")])
    out = upcoming_term_reminders(user, TODAY)
    assert out and out[0]["days_until"] == 0


# ------------------------- days_until = earliest qualifying ------------------ #

def test_days_until_uses_the_start_when_both_in_window(app, make_user):
    user = make_user()
    _member(user, "Jamie", [("Term", "2026-07-23", "2026-07-28")])  # start +3, end +8
    assert upcoming_term_reminders(user, TODAY)[0]["days_until"] == 3


def test_days_until_uses_the_end_when_start_already_passed(app, make_user):
    user = make_user()
    _member(user, "Jamie", [("Term", "2026-07-10", "2026-07-25")])  # start past, end +5
    out = upcoming_term_reminders(user, TODAY)
    assert out and out[0]["days_until"] == 5


# ----------------------- one child, multiple terms -------------------------- #

def test_one_child_multiple_upcoming_terms_are_separate_entries(app, make_user):
    user = make_user()
    _member(user, "Jamie", [
        ("Autumn Term", "2026-07-25", "2026-10-23"),   # +5
        ("Inset Day", "2026-07-22", "2026-07-22"),     # +2
    ])
    out = upcoming_term_reminders(user, TODAY)
    assert [r["label"] for r in out] == ["Inset Day", "Autumn Term"]  # soonest first, both present


# ----------------------- deterministic tie-breaking ------------------------- #

def test_equal_days_until_breaks_by_end_then_name(app, make_user):
    """Two terms with the same days_until AND start date: earlier end wins; when
    end also ties, child name (casefold) wins."""
    user = make_user()
    _member(user, "Bob", [("T", "2026-07-25", "2026-07-30")])     # +5, end 07-30
    _member(user, "alice", [("T", "2026-07-25", "2026-07-30")])   # +5, end 07-30 (same) -> name breaks
    _member(user, "Zoe", [("T", "2026-07-25", "2026-08-15")])     # +5, later end -> comes last
    out = upcoming_term_reminders(user, TODAY)
    assert [r["child_name"] for r in out] == ["alice", "Bob", "Zoe"]


def test_multiple_children_same_reminder_date_order_by_name(app, make_user):
    user = make_user()
    _member(user, "Sam", [("Term", "2026-07-25", "2026-07-26")])
    _member(user, "Alex", [("Term", "2026-07-25", "2026-07-26")])
    out = upcoming_term_reminders(user, TODAY)
    assert [r["child_name"] for r in out] == ["Alex", "Sam"]  # all keys tie until child_name


def test_identical_entries_break_by_family_member_id(app, make_user):
    """Same name, same term on two members: the unique family_member_id is the
    final total-order guarantee."""
    user = make_user()
    a = _member(user, "Sam", [("Term", "2026-07-25", "2026-07-26")])
    b = _member(user, "Sam", [("Term", "2026-07-25", "2026-07-26")])
    expected = sorted([str(a.id), str(b.id)])
    out = upcoming_term_reminders(user, TODAY)
    assert [r["family_member_id"] for r in out] == expected


def test_order_is_deterministic_regardless_of_insert_order(app, make_user):
    """Insert in reverse-of-expected order; the output must still be the sorted
    order, and calling twice must be byte-identical."""
    user = make_user()
    # Inserted latest-first on purpose.
    _member(user, "Jamie", [("Late", "2026-08-01", "2026-08-10")])    # +12
    _member(user, "Jamie", [("Mid", "2026-07-28", "2026-07-30")])     # +8
    _member(user, "Jamie", [("Soon", "2026-07-22", "2026-07-23")])    # +2
    first = upcoming_term_reminders(user, TODAY)
    second = upcoming_term_reminders(user, TODAY)
    assert first == second                                   # repeated executions identical
    assert [r["label"] for r in first] == ["Soon", "Mid", "Late"]  # data-derived order, not insert order


def test_soft_deleted_child_is_excluded(app, make_user):
    user = make_user()
    _member(user, "Gone", [("Term", "2026-07-25", "2026-07-26")], deleted=True)
    assert upcoming_term_reminders(user, TODAY) == []


def test_only_the_callers_children_are_read(app, make_user):
    owner = make_user(email="owner@example.com")
    other = make_user(email="other@example.com")
    _member(other, "NotMine", [("Term", "2026-07-25", "2026-07-26")])
    assert upcoming_term_reminders(owner, TODAY) == []


def test_window_constant_is_named():
    assert term_reminders.TERM_REMINDER_WINDOW_DAYS == 14
