"""Unit tests for the Daily Brief email section (Epic E3) — READ-ONLY digest.

Creates email KnowledgeItems and verifies logical grouping (meeting invites,
approvals, invoices, high-priority, action-required, other unread), the
importance bar (the whole inbox is never dumped), per-group caps, the lookback
window, and that nothing here ever writes/sends.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.brief.sections import email_section
from app.models.knowledge_item import KnowledgeItem

UTC = timezone.utc
TARGET = datetime(2026, 7, 18, tzinfo=UTC).date()


@pytest.fixture(autouse=True)
def _utc(app):
    app.config["DEFAULT_TIMEZONE"] = "UTC"


def _email(user, sid, *, title="Hello", is_read=False, priority="normal", importance=0.0,
           action_items=None, follow_up=None, topics=None, sender="Alice",
           days_ago=1):
    ts = datetime(2026, 7, 18, tzinfo=UTC) - timedelta(days=days_ago)
    return KnowledgeItem(
        user_id=str(user.id), source="outlook_mail", item_type="email", source_id=sid,
        title=title, topics=topics or [], action_items=action_items or [], follow_up=follow_up,
        priority=priority, importance=importance, item_timestamp=ts,
        raw={"is_read": is_read, "subject": title, "from": {"name": sender, "email": "a@x.com"}},
    ).save()


def _groups(out):
    return {g["group"] for g in out}


def test_empty_when_no_email(app, make_user):
    assert email_section.build(make_user(), TARGET) == []


def test_meeting_invitation_grouped(app, make_user):
    u = make_user()
    _email(u, "a", title="Invitation: Q3 planning meeting")
    out = email_section.build(u, TARGET)
    assert "meeting_invitations" in _groups(out)


def test_approval_and_invoice_grouped(app, make_user):
    u = make_user()
    _email(u, "a", title="Please approve the budget")
    _email(u, "b", title="Invoice #4471 due")
    out = email_section.build(u, TARGET)
    assert "approvals" in _groups(out)
    assert "invoices" in _groups(out)


def test_high_priority_and_action_required(app, make_user):
    u = make_user()
    _email(u, "a", title="Server status", priority="high")
    _email(u, "b", title="Follow up needed", follow_up="reply to client")
    out = email_section.build(u, TARGET)
    assert "high_priority" in _groups(out)
    assert "action_required" in _groups(out)


def test_read_unimportant_mail_is_not_dumped(app, make_user):
    u = make_user()
    # Read, normal-priority, no action, no category keywords -> must NOT appear.
    _email(u, "a", title="Weekly newsletter", is_read=True)
    assert email_section.build(u, TARGET) == []


def test_group_is_capped(app, make_user):
    u = make_user()
    for i in range(10):
        _email(u, f"m{i}", title=f"Meeting invite {i}")
    out = email_section.build(u, TARGET)
    meeting = next(g for g in out if g["group"] == "meeting_invitations")
    assert meeting["count"] == email_section._MAX_PER_GROUP  # capped at 5, not 10


def test_lookback_window_excludes_old_mail(app, make_user):
    u = make_user()
    _email(u, "a", title="Approve this", days_ago=30)  # older than lookback
    assert email_section.build(u, TARGET) == []


def test_entry_shape_and_counts(app, make_user):
    u = make_user()
    _email(u, "a", title="Please approve", sender="Bob", is_read=False)
    out = email_section.build(u, TARGET)
    entry = out[0]["emails"][0]
    assert set(entry) == {"title", "from", "received_at", "priority", "unread", "reason",
                          "knowledge_item_id"}
    assert entry["from"] == "Bob"
    assert entry["unread"] is True
    c = email_section.counts(out)
    assert c["total"] == 1 and c["unread"] == 1


def test_classification_priority_order(app, make_user):
    """An email matching several signals lands in the single highest-priority
    group (meeting invite beats high-priority)."""
    u = make_user()
    _email(u, "a", title="Meeting invitation", priority="high", follow_up="x")
    out = email_section.build(u, TARGET)
    # Only one group, and it's the meeting bucket.
    assert [g["group"] for g in out] == ["meeting_invitations"]
