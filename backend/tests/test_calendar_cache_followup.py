"""Calendar list analysis short-circuit via collect."""
from datetime import datetime

from app.automation import collect_service
from app.models.conversation import Conversation

NOW = datetime(2026, 7, 19, 9, 0)

EVENTS = [
    {"id": "e1", "summary": "Prakash sync",
     "start": {"dateTime": "2026-07-19T14:00:00+00:00"}},
    {"id": "e2", "summary": "Optional FYI sync",
     "start": {"dateTime": "2026-07-19T15:00:00+00:00"}},
]


def test_calendar_analysis_uses_last_search_results(app, make_user, monkeypatch):
    user = make_user()
    conv = Conversation(user_id=str(user.id), title="t").save()
    Conversation.objects(id=conv.id).update_one(
        set__calendar_context={"last_search_results": EVENTS, "lastWindow": "today"},
    )
    # If analysis wrongly hits list_events, fail.
    called = {"n": 0}

    def boom(*a, **k):
        called["n"] += 1
        raise AssertionError("should not list events for cache analysis")

    monkeypatch.setattr(
        "app.automation.calendar_flow.list_events_between", boom, raising=False,
    )

    r = collect_service.collect(
        user, app.config, "Which meeting is most important?",
        state={}, now=NOW, conversation_id=str(conv.id),
    )
    assert r.get("reply") == "calendar_result"
    assert "Prakash" in (r.get("message") or "") or "FYI" in (r.get("message") or "")
    assert called["n"] == 0
