"""Unit tests for the Daily Brief reminders section (Epic E3).

Reminders are derived from extracted deadlines + action-item due dates on
KnowledgeItems. Uses the in-memory DB to create items and covers bucketing
(missed/today/upcoming), horizon/lookback windows, dedup, recurring flag, and
the empty state.
"""
from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from app.brief.sections import reminders_section
from app.models.knowledge_item import KnowledgeItem

TARGET = date(2026, 7, 18)
UTC = timezone.utc


@pytest.fixture(autouse=True)
def _utc(app):
    app.config["DEFAULT_TIMEZONE"] = "UTC"


def _item(user, *, deadlines=None, action_items=None, raw=None, source="outlook_mail",
          title="Item", ts=None, sid="s1"):
    return KnowledgeItem(
        user_id=str(user.id), source=source, item_type="email", source_id=sid,
        title=title, deadlines=deadlines or [], action_items=action_items or [],
        raw=raw or {}, item_timestamp=ts or datetime(2026, 7, 17, tzinfo=UTC),
    ).save()


def test_empty_when_no_knowledge(app, make_user):
    assert reminders_section.build(make_user(), UTC, TARGET) == []


def test_buckets_missed_today_upcoming(app, make_user):
    u = make_user()
    _item(u, sid="a", deadlines=[{"label": "Missed one", "date": "2026-07-15"}])
    _item(u, sid="b", deadlines=[{"label": "Due today", "date": "2026-07-18"}])
    _item(u, sid="c", deadlines=[{"label": "Coming up", "date": "2026-07-20"}])
    out = reminders_section.build(u, UTC, TARGET)
    by_label = {r["label"]: r["bucket"] for r in out}
    assert by_label == {"Missed one": "missed", "Due today": "today", "Coming up": "upcoming"}
    # missed sorts first
    assert out[0]["bucket"] == "missed"


def test_action_item_due_dates_become_reminders(app, make_user):
    u = make_user()
    _item(u, sid="a", action_items=[{"text": "Send report", "due": "2026-07-18"}])
    out = reminders_section.build(u, UTC, TARGET)
    assert out and out[0]["label"] == "Send report"


def test_far_past_and_far_future_excluded(app, make_user):
    u = make_user()
    _item(u, sid="a", deadlines=[{"label": "Ancient", "date": "2026-01-01"}])   # beyond lookback
    _item(u, sid="b", deadlines=[{"label": "Distant", "date": "2026-12-01"}])   # beyond horizon
    assert reminders_section.build(u, UTC, TARGET) == []


def test_dedup_same_label_and_date(app, make_user):
    u = make_user()
    _item(u, sid="a", deadlines=[{"label": "Pay tax", "date": "2026-07-18"}],
          action_items=[{"text": "Pay tax", "due": "2026-07-18"}])
    out = reminders_section.build(u, UTC, TARGET)
    assert len(out) == 1  # deduped by (label, date)


def test_recurring_flag_from_raw(app, make_user):
    u = make_user()
    _item(u, sid="a", deadlines=[{"label": "Weekly sync", "date": "2026-07-18"}],
          raw={"is_recurring": True})
    out = reminders_section.build(u, UTC, TARGET)
    assert out[0]["recurring"] is True
    assert reminders_section.counts(out)["recurring"] == 1


def test_deleted_items_ignored(app, make_user):
    u = make_user()
    it = _item(u, sid="a", deadlines=[{"label": "Gone", "date": "2026-07-18"}])
    it.is_deleted = True
    it.save()
    assert reminders_section.build(u, UTC, TARGET) == []


def test_undated_deadlines_skipped_not_crash(app, make_user):
    u = make_user()
    _item(u, sid="a", deadlines=[{"label": "No date"}, {"label": "Bad date", "date": "not-a-date"}])
    assert reminders_section.build(u, UTC, TARGET) == []
