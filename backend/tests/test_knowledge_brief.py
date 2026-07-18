"""Phase 5 — proactive daily briefing from the knowledge base.

Verifies the KB-sourced sections (unanswered emails, deadlines, follow-ups) and
that they wire into the brief envelope additively (opt-in, so the existing
events-only brief is unchanged when knowledge is off).
"""
from __future__ import annotations

from datetime import date

from app.brief import brief_service, knowledge_brief
from app.models.knowledge_item import KnowledgeItem


def _seed(user, **kwargs):
    defaults = dict(user_id=str(user.id), source="outlook_mail", item_type="email",
                    source_id=kwargs.pop("sid", "s1"), is_deleted=False)
    defaults.update(kwargs)
    item = KnowledgeItem(**defaults)
    item.save()
    return item


def test_unanswered_emails_section(app, make_user):
    user = make_user()
    from datetime import datetime, timezone
    _seed(user, sid="m1", title="Please review", priority="high",
          raw={"from": {"name": "Sarah", "email": "sarah@x.com"}, "is_read": False},
          item_timestamp=datetime.now(timezone.utc))
    out = knowledge_brief.build_knowledge_brief(user, date.today())
    assert len(out["unanswered_emails"]) == 1
    assert out["unanswered_emails"][0]["from"] == "Sarah"
    assert any("awaiting a reply" in s for s in out["suggestions"])


def test_deadlines_within_horizon(app, make_user):
    user = make_user()
    from datetime import datetime, timezone, timedelta
    soon = (date.today() + timedelta(days=2)).isoformat()
    far = (date.today() + timedelta(days=90)).isoformat()
    _seed(user, sid="t1", item_type="task", title="Ship API",
          deadlines=[{"label": "Ship API", "date": soon}, {"label": "later", "date": far}],
          item_timestamp=datetime.now(timezone.utc))
    out = knowledge_brief.build_knowledge_brief(user, date.today())
    labels = [d["label"] for d in out["deadlines"]]
    assert "Ship API" in labels
    assert "later" not in labels  # beyond the horizon


def test_brief_envelope_knowledge_placeholder_when_disabled(app, make_user):
    # include_knowledge defaults False -> null placeholder, additive contract intact.
    user = make_user()
    brief = brief_service.get_daily_brief(user, tz_name="UTC")
    assert "knowledge" in brief
    assert brief["knowledge"] is None


def test_brief_envelope_populates_knowledge_when_enabled(app, make_user):
    user = make_user()
    from datetime import datetime, timezone
    _seed(user, sid="m1", title="Please review", priority="high",
          raw={"from": {"name": "Sarah", "email": "sarah@x.com"}, "is_read": False},
          item_timestamp=datetime.now(timezone.utc))
    brief = brief_service.get_daily_brief(user, tz_name="UTC", include_knowledge=True)
    assert brief["knowledge"] is not None
    assert len(brief["knowledge"]["unanswered_emails"]) == 1
    assert any("awaiting a reply" in s for s in brief["suggestions"])
