"""Accept-suggestion execution (Daily Brief → run intended READ action)."""
from __future__ import annotations

from app.automation import suggestion_execution as se
from app.models.suggestion import Suggestion


def _suggestion(**kwargs) -> Suggestion:
    fields = {
        "user_id": "u1",
        "source": "calendar_schedule",
        "title": "Back-to-back",
        "short_message": "…",
        "metadata": {},
    }
    fields.update(kwargs)
    return Suggestion(**fields)


def test_resolve_phrase_from_source_default():
    action = se.resolve_action(_suggestion(source="gmail_time_sensitive", metadata={}))
    assert action == {"kind": "phrase", "phrase": "Show unread emails"}


def test_resolve_phrase_from_metadata_overrides_default():
    action = se.resolve_action(_suggestion(metadata={"phrase": "Today's emails"}))
    assert action["phrase"] == "Today's emails"


def test_resolve_open_link_for_meet_upcoming():
    action = se.resolve_action(_suggestion(
        source="meet_upcoming",
        metadata={"meeting_link": "https://meet.google.com/abc"},
    ))
    assert action == {"kind": "open_link", "url": "https://meet.google.com/abc"}


def test_resolve_explicit_read_tool():
    action = se.resolve_action(_suggestion(metadata={
        "tool": "calendar_list_events",
        "params": {"max_results": 5},
    }))
    assert action["kind"] == "tool"
    assert action["tool"] == "calendar_list_events"


def test_write_tool_rejected_at_runtime(app, make_user, monkeypatch):
    user = make_user()
    calls = []

    def boom(*a, **k):
        calls.append(1)
        raise AssertionError("write must not run")

    monkeypatch.setattr(se.tool_registry, "run_read", boom)
    # calendar_create_event is write mode — should refuse before run_read.
    out = se.run_action(user, app.config, _suggestion(metadata={
        "tool": "calendar_create_event",
        "params": {"title": "Nope"},
    }))
    assert out["ok"] is False
    assert out["reason"] == "write_requires_chat"
    assert calls == []


def test_should_complete_skips_not_connected():
    assert se.should_complete({"ok": True, "kind": "phrase", "reply": "not_connected"}) is False
    assert se.should_complete({"ok": True, "kind": "open_link", "url": "https://x"}) is True
    assert se.should_complete({"ok": False}) is False


def test_accept_api_returns_execution(client, make_user, auth_headers, monkeypatch):
    user = make_user()
    headers = auth_headers(user)
    s = Suggestion(
        user_id=str(user.id), source="meet_upcoming",
        title="Meeting soon", short_message="join",
        metadata={"meeting_link": "https://meet.google.com/xyz"},
    ).save()

    r = client.post(f"/api/suggestions/{s.id}/accept", headers=headers)
    assert r.status_code == 200
    body = r.get_json()
    assert body["execution"]["ok"] is True
    assert body["execution"]["kind"] == "open_link"
    assert body["execution"]["url"] == "https://meet.google.com/xyz"
    # open_link completes the suggestion
    assert body["status"] == "completed"
