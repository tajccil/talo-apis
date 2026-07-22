"""Tests for the August-live rule plugins (US-E4-API-3): one fire/no-fire
pair per rule, reading straight off a hand-built ``brief_context`` (the same
shape ``get_full_brief`` assembles) rather than mocking connectors again.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.automation import suggestion_engine
from app.automation.suggestion_rules import REGISTERED_RULES
from app.automation.suggestion_rules.calendar_schedule import CalendarScheduleRule
from app.automation.suggestion_rules.gift_reminder import GiftReminderRule
from app.automation.suggestion_rules.gmail_time_sensitive import GmailTimeSensitiveRule
from app.automation.suggestion_rules.meet_upcoming import MeetUpcomingRule
from app.automation.suggestion_rules.public_holiday import PublicHolidayRule
from app.automation.suggestion_rules.tasks_due import TasksDueRule
from app.automation.suggestion_rules.term_date import TermDateRule
from app.automation.suggestion_rules.travel_time import TravelTimeRule
from app.automation.suggestion_rules.weather_context import WeatherContextRule
from app.models.family_member import FamilyMember


@pytest.fixture()
def user(make_user):
    return make_user(email="parent@example.com")


def _event(id_, start, end, *, cancelled=False, all_day=False, meeting_link=None, title="Meeting"):
    return {
        "id": id_, "title": title, "start_time": start, "end_time": end,
        "cancelled": cancelled, "all_day": all_day, "meeting_link": meeting_link,
    }


# --- calendar_schedule -------------------------------------------------------

def test_calendar_schedule_fires_on_back_to_back_events(user):
    ctx = {"calendar": [
        _event("a", "2026-07-19T09:00:00+00:00", "2026-07-19T10:00:00+00:00"),
        _event("b", "2026-07-19T10:05:00+00:00", "2026-07-19T11:00:00+00:00"),
    ]}
    result = CalendarScheduleRule().evaluate(user, ctx)
    assert result is not None
    assert result.source == "calendar_schedule"


def test_calendar_schedule_does_not_fire_with_gaps(user):
    ctx = {"calendar": [
        _event("a", "2026-07-19T09:00:00+00:00", "2026-07-19T10:00:00+00:00"),
        _event("b", "2026-07-19T10:30:00+00:00", "2026-07-19T11:00:00+00:00"),
    ]}
    assert CalendarScheduleRule().evaluate(user, ctx) is None


def test_calendar_schedule_ignores_cancelled_events(user):
    ctx = {"calendar": [
        _event("a", "2026-07-19T09:00:00+00:00", "2026-07-19T10:00:00+00:00", cancelled=True),
        _event("b", "2026-07-19T10:05:00+00:00", "2026-07-19T11:00:00+00:00"),
    ]}
    assert CalendarScheduleRule().evaluate(user, {"calendar": []}) is None
    assert CalendarScheduleRule().evaluate(user, ctx) is None


# --- travel_time --------------------------------------------------------------

def test_travel_time_fires_on_long_commute(user):
    ctx = {"travel": {"duration_seconds": 2400, "destination": "Office"}}
    result = TravelTimeRule().evaluate(user, ctx)
    assert result is not None
    assert result.source == "travel_time"


def test_travel_time_does_not_fire_on_short_commute(user):
    ctx = {"travel": {"duration_seconds": 600, "heavy_traffic": False}}
    assert TravelTimeRule().evaluate(user, ctx) is None


def test_travel_time_fires_on_heavy_traffic_even_if_short(user):
    ctx = {"travel": {"duration_seconds": 600, "heavy_traffic": True}}
    assert TravelTimeRule().evaluate(user, ctx) is not None


# --- weather_context -----------------------------------------------------------

def test_weather_context_fires_on_rain(user):
    ctx = {"weather": {"condition": "Light rain"}}
    result = WeatherContextRule().evaluate(user, ctx)
    assert result is not None
    assert result.source == "weather_context"


def test_weather_context_does_not_fire_on_clear_skies(user):
    ctx = {"weather": {"condition": "Clear", "precipitation_chance_percent": 5}}
    assert WeatherContextRule().evaluate(user, ctx) is None


# --- gift_reminder -------------------------------------------------------------

def test_gift_reminder_fires_seven_days_before_birthday(user):
    FamilyMember(user_id=str(user.id), name="Sam", date_of_birth=datetime(2018, 7, 26, tzinfo=timezone.utc)).save()
    result = GiftReminderRule().evaluate(user, {"date": "2026-07-19"})
    assert result is not None
    assert result.source == "gift_reminder"


def test_gift_reminder_does_not_fire_outside_window(user):
    FamilyMember(user_id=str(user.id), name="Sam", date_of_birth=datetime(2018, 12, 25, tzinfo=timezone.utc)).save()
    assert GiftReminderRule().evaluate(user, {"date": "2026-07-19"}) is None


def test_gift_reminder_ignores_soft_deleted_members(user):
    FamilyMember(
        user_id=str(user.id), name="Sam", date_of_birth=datetime(2018, 7, 26, tzinfo=timezone.utc),
        deleted_at=datetime.now(timezone.utc),
    ).save()
    assert GiftReminderRule().evaluate(user, {"date": "2026-07-19"}) is None


# --- tasks_due -----------------------------------------------------------------

def test_tasks_due_fires_on_overdue_task(user):
    ctx = {"tasks": [{"id": "t1", "title": "Submit report", "bucket": "overdue"}]}
    result = TasksDueRule().evaluate(user, ctx)
    assert result is not None
    assert result.source == "tasks_due"


def test_tasks_due_does_not_fire_without_overdue(user):
    ctx = {"tasks": [{"id": "t1", "title": "Buy milk", "bucket": "today"}]}
    assert TasksDueRule().evaluate(user, ctx) is None


# --- meet_upcoming -------------------------------------------------------------

def test_meet_upcoming_fires_within_window(user):
    soon = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    ctx = {"calendar": [_event("m1", soon, soon, meeting_link="https://meet.google.com/abc", title="Standup")]}
    result = MeetUpcomingRule().evaluate(user, ctx)
    assert result is not None
    assert result.source == "meet_upcoming"


def test_meet_upcoming_does_not_fire_without_a_link(user):
    soon = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    ctx = {"calendar": [_event("m1", soon, soon, meeting_link=None)]}
    assert MeetUpcomingRule().evaluate(user, ctx) is None


def test_meet_upcoming_does_not_fire_far_in_the_future(user):
    later = (datetime.now(timezone.utc) + timedelta(hours=5)).isoformat()
    ctx = {"calendar": [_event("m1", later, later, meeting_link="https://meet.google.com/abc")]}
    assert MeetUpcomingRule().evaluate(user, ctx) is None


# --- gmail_time_sensitive -------------------------------------------------------

def test_gmail_time_sensitive_fires_on_high_priority(user):
    ctx = {"importantEmails": [{"group": "high_priority", "count": 2}]}
    result = GmailTimeSensitiveRule().evaluate(user, ctx)
    assert result is not None
    assert result.source == "gmail_time_sensitive"


def test_gmail_time_sensitive_does_not_fire_on_other_groups(user):
    ctx = {"importantEmails": [{"group": "invoices", "count": 3}]}
    assert GmailTimeSensitiveRule().evaluate(user, ctx) is None


# --- guarded/inert rules ---------------------------------------------------

def test_term_date_returns_none_without_upcoming_dates(user):
    # No family members / no term dates for this user -> nothing to surface.
    # (The firing behaviour lives in test_suggestion_rules_term_date.py.)
    assert TermDateRule().evaluate(user, {"calendar": [], "date": "2026-07-19"}) is None


def test_public_holiday_always_returns_none(user):
    assert PublicHolidayRule().evaluate(user, {"date": "2026-07-19"}) is None


# --- full engine, quiet context (regression guard) --------------------------

def test_no_rules_fire_when_no_trigger_conditions_met(user):
    """A full engine run with a genuinely quiet context must yield zero
    candidates -- regression guard against an always-firing rule."""
    quiet_context = {
        "date": "2026-07-19",
        "calendar": [_event("a", "2026-07-19T09:00:00+00:00", "2026-07-19T10:00:00+00:00")],
        "tasks": [{"id": "t1", "title": "Buy milk", "bucket": "today"}],
        "importantEmails": [],
        "weather": {"condition": "Clear", "precipitation_chance_percent": 5},
        "travel": {"duration_seconds": 300, "heavy_traffic": False},
    }
    assert suggestion_engine.run_suggestion_engine(user, {}, quiet_context) is None


def test_all_real_rules_are_registered():
    names = {r.name for r in REGISTERED_RULES}
    assert names == {
        "calendar_schedule", "travel_time", "weather_context", "gift_reminder",
        "tasks_due", "meet_upcoming", "gmail_time_sensitive", "term_date", "public_holiday",
        "chat_stub", "groups_stub", "news_stub", "keep_stub", "travel_stub",
    }
