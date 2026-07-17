"""US-E3-API-3 — personalised greeting (name + event count + time of day)."""
from __future__ import annotations

from datetime import datetime

import pytest

from app.brief.templates import build_greeting

_MORNING = datetime(2026, 7, 25, 8, 0)
_AFTERNOON = datetime(2026, 7, 25, 14, 0)
_EVENING = datetime(2026, 7, 25, 20, 0)


def test_build_greeting_includes_name_and_count():
    g = build_greeting("Alex", 3, now=_MORNING)
    assert "Alex" in g
    assert "3 events" in g
    assert g.startswith("Good morning")


def test_build_greeting_one_event_is_singular():
    assert "1 event today" in build_greeting("Alex", 1, now=_MORNING)
    assert "1 events" not in build_greeting("Alex", 1, now=_MORNING)


def test_build_greeting_no_name_falls_back():
    g = build_greeting(None, 2, now=_AFTERNOON)
    assert "None" not in g and "undefined" not in g
    assert "2 events" in g
    # No stray comma/space where the name would go.
    assert g == "Good afternoon! You have 2 events today."


def test_build_greeting_blank_name_treated_as_no_name():
    assert build_greeting("   ", 2, now=_AFTERNOON) == "Good afternoon! You have 2 events today."


def test_build_greeting_zero_events():
    g = build_greeting("Alex", 0, now=_MORNING)
    assert "0 events" not in g
    assert "free day" in g
    assert g.strip() != ""


@pytest.mark.parametrize("now,word", [
    (_MORNING, "morning"),
    (_AFTERNOON, "afternoon"),
    (_EVENING, "evening"),
])
def test_build_greeting_time_of_day(now, word):
    assert f"Good {word}" in build_greeting("Alex", 1, now=now)
