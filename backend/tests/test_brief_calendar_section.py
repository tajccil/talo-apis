"""Unit tests for the Daily Brief calendar section (Epic E3).

Pure reshaping of the unified event feed — no app/DB context needed. Covers the
derived flags (all-day, duration, recurring, cancelled), pass-through of optional
fields without fabrication, and the headline counts.
"""
from __future__ import annotations

from app.brief.sections import calendar_section


def _ev(**kw):
    base = {"id": "e1", "title": "Meeting", "start_time": "2026-07-18T09:00:00Z",
            "end_time": "2026-07-18T10:00:00Z", "location": None, "provider": "google"}
    base.update(kw)
    return base


def test_timed_event_gets_duration_and_not_all_day():
    out = calendar_section.enrich_event(_ev())
    assert out["all_day"] is False
    assert out["duration_minutes"] == 60
    assert out["status"] == "confirmed"
    assert out["cancelled"] is False


def test_all_day_event_detected_from_bare_date():
    out = calendar_section.enrich_event(_ev(start_time="2026-07-18", end_time="2026-07-19"))
    assert out["all_day"] is True
    # All-day events have no meaningful minute duration.
    assert out["duration_minutes"] is None


def test_cancelled_status_flags_event_but_keeps_it():
    out = calendar_section.enrich_event(_ev(status="cancelled"))
    assert out["cancelled"] is True
    assert out["status"] == "cancelled"


def test_recurring_detected_from_any_of_several_provider_fields():
    assert calendar_section.enrich_event(_ev(recurring=True))["recurring"] is True
    assert calendar_section.enrich_event(_ev(is_recurring=True))["recurring"] is True
    assert calendar_section.enrich_event(_ev(recurring_event_id="abc"))["recurring"] is True
    assert calendar_section.enrich_event(_ev())["recurring"] is False


def test_optional_fields_passed_through_when_present_never_fabricated():
    rich = _ev(attendees=[{"email": "a@x.com"}], hangout_link="https://meet/x", priority="high")
    out = calendar_section.enrich_event(rich)
    assert out["attendees"] == [{"email": "a@x.com"}]
    assert out["meeting_link"] == "https://meet/x"
    assert out["priority"] == "high"
    # A plain event fabricates nothing.
    plain = calendar_section.enrich_event(_ev())
    assert plain["attendees"] == []
    assert plain["meeting_link"] is None
    assert plain["priority"] is None


def test_negative_or_zero_duration_is_none():
    out = calendar_section.enrich_event(_ev(start_time="2026-07-18T10:00:00Z",
                                            end_time="2026-07-18T09:00:00Z"))
    assert out["duration_minutes"] is None


def test_build_and_counts():
    events = [
        _ev(id="a", start_time="2026-07-18T09:00:00Z", end_time="2026-07-18T10:00:00Z", location="HQ"),
        _ev(id="b", start_time="2026-07-18", end_time="2026-07-19"),  # all-day
        _ev(id="c", status="cancelled"),
        _ev(id="d", recurring=True),
    ]
    cal = calendar_section.build(events)
    assert len(cal) == 4
    c = calendar_section.counts(cal)
    assert c["total"] == 4
    assert c["active"] == 3          # cancelled excluded from active
    assert c["all_day"] == 1
    assert c["cancelled"] == 1
    assert c["recurring"] == 1
    assert c["with_location"] == 1


def test_build_handles_empty():
    assert calendar_section.build([]) == []
    assert calendar_section.counts([])["total"] == 0
