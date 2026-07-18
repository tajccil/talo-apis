"""Unit tests for the Daily Brief summary + suggestions + greeting context (E3).

All three are deterministic and data-driven — no clause/suggestion appears
without a backing signal. Pure functions, no app context needed.
"""
from __future__ import annotations

from datetime import datetime, timezone

from app.brief.sections import summary_section
from app.brief.templates import build_brief_greeting, build_context_line

UTC = timezone.utc


def _ev(title, start, cancelled=False, all_day=False, end=None):
    return {"title": title, "start_time": start, "end_time": end, "cancelled": cancelled,
            "all_day": all_day, "location": None}


# --- summary ---------------------------------------------------------------
def test_summary_no_meetings():
    s = summary_section.build_summary(calendar=[], tasks=[], reminders=[], email_groups=[],
                                      weather=None, travel=None, tz=UTC)
    assert "no meetings" in s.lower()
    assert s.endswith(".")


def test_summary_counts_active_meetings_only():
    cal = [_ev("Standup", "2026-07-18T09:00:00Z", end="2026-07-18T09:15:00Z"),
           _ev("Cancelled", "2026-07-18T10:00:00Z", cancelled=True)]
    s = summary_section.build_summary(calendar=cal, tasks=[], reminders=[], email_groups=[],
                                      weather=None, travel=None, tz=UTC)
    assert "1 meeting today" in s
    assert "Standup" in s


def test_summary_weaves_tasks_email_reminders():
    cal = []
    tasks = [{"bucket": "overdue", "completed": False}, {"bucket": "today", "completed": False}]
    reminders = [{"bucket": "missed", "recurring": False}]
    emails = [{"group": "high_priority", "count": 2,
               "emails": [{"unread": True}, {"unread": True}]}]
    s = summary_section.build_summary(calendar=cal, tasks=tasks, reminders=reminders,
                                      email_groups=emails, weather=None, travel=None, tz=UTC)
    assert "1 task overdue" in s
    assert "2 emails" in s
    assert "missed reminder" in s


def test_summary_appends_weather_and_travel_sentences():
    s = summary_section.build_summary(
        calendar=[], tasks=[], reminders=[], email_groups=[],
        weather={"summary": "It's 20°C and clear."},
        travel={"summary": "Leave by 8:30 AM."}, tz=UTC)
    assert "It's 20°C and clear." in s
    assert "Leave by 8:30 AM." in s


# --- suggestions -----------------------------------------------------------
def test_suggestions_are_data_driven():
    now = datetime(2026, 7, 18, 8, 0, tzinfo=UTC)
    out = summary_section.build_suggestions(
        calendar=[], tasks=[{"bucket": "overdue", "completed": False}],
        reminders=[{"bucket": "missed", "recurring": False}],
        email_groups=[{"group": "action_required", "count": 1, "emails": [{"unread": True}]}],
        weather={"condition": "Rain", "precipitation_chance_percent": 80},
        travel={"summary": "Leave by 8:30.", "suggestions": ["Traffic is heavy."]},
        now_local=now)
    joined = " ".join(out)
    assert "umbrella" in joined.lower()
    assert "Traffic is heavy." in out
    assert any("overdue" in s for s in out)
    assert any("missed reminder" in s for s in out)
    assert any("important email" in s for s in out)


def test_no_suggestions_without_signals():
    now = datetime(2026, 7, 18, 8, 0, tzinfo=UTC)
    out = summary_section.build_suggestions(calendar=[], tasks=[], reminders=[], email_groups=[],
                                            weather=None, travel=None, now_local=now)
    assert out == []


def test_suggestions_capped_and_deduped():
    now = datetime(2026, 7, 18, 8, 0, tzinfo=UTC)
    out = summary_section.build_suggestions(
        calendar=[], tasks=[], reminders=[], email_groups=[],
        weather=None,
        travel={"summary": "Leave now.", "suggestions": ["Leave now.", "Leave now."]},
        now_local=now)
    assert out.count("Leave now.") == 1  # deduped


# --- greeting context ------------------------------------------------------
def test_greeting_imminent_meeting():
    now = datetime(2026, 7, 18, 8, 30, tzinfo=UTC)
    cal = [_ev("Standup", "2026-07-18T09:00:00Z")]
    g = build_brief_greeting("Alex", cal, now=now)
    assert "Alex" in g
    assert "30 minutes" in g


def test_greeting_busy_day():
    now = datetime(2026, 7, 18, 6, 0, tzinfo=UTC)
    cal = [_ev(f"M{i}", f"2026-07-18T{12 + i:02d}:00:00Z") for i in range(5)]
    g = build_brief_greeting("Alex", cal, now=now)
    assert "busy" in g.lower()


def test_greeting_free_afternoon_in_morning():
    now = datetime(2026, 7, 18, 9, 0, tzinfo=UTC)
    # Only an already-finished morning event -> nothing upcoming, morning now.
    cal = [_ev("Early", "2026-07-18T07:00:00Z")]
    line = build_context_line(cal, now)
    assert "afternoon" in line.lower()


def test_greeting_cancelled_events_do_not_count():
    now = datetime(2026, 7, 18, 6, 0, tzinfo=UTC)
    cal = [_ev("Cancelled", "2026-07-18T09:00:00Z", cancelled=True)]
    g = build_brief_greeting("Alex", cal, now=now)
    assert "free day" in g  # the only event is cancelled -> free day
