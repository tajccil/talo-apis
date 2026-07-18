"""Status verification: "did you send it?" / "did you invite Jagan?" re-checks
the LIVE calendar rather than trusting local memory (US: always verify before
answering status questions)."""
from __future__ import annotations

import pytest

from app.automation import collect_service, status_verification as sv


# --- is_status_check ---------------------------------------------------------

def test_is_status_check_matrix():
    for msg in ("did you send it?", "did you invite Jagan?", "is it done?",
                "has it been created", "did the invite go through", "did you add it"):
        assert sv.is_status_check(msg) is True, msg
    for msg in ("create a meeting tomorrow", "what do I have today",
                "send an email to Sarah", "schedule a call at 3pm"):
        assert sv.is_status_check(msg) is False, msg


# --- verify_last_event -------------------------------------------------------

_EVENT = {"id": "e1", "summary": "Project sync", "start": "2026-07-20T11:00:00",
          "calendar_id": "primary", "provider": "google"}


def _live(attendees=None, status="confirmed"):
    return {"id": "e1", "summary": "Project sync",
            "start": {"dateTime": "2026-07-20T11:00:00Z"},
            "status": status, "attendees": attendees or []}


def test_no_remembered_event(app, make_user):
    out = sv.verify_last_event(make_user(), {}, "did you send it?")
    assert "don't have a recent" in out.lower()


def test_event_gone_answers_honestly(app, make_user, monkeypatch):
    def boom(u, tool, params):
        raise RuntimeError("404")
    monkeypatch.setattr(sv.tool_registry, "run_read", boom)
    out = sv.verify_last_event(make_user(), {"last_created_event": _EVENT}, "is it done?")
    assert out.lower().startswith("no")


def test_cancelled_event(app, make_user, monkeypatch):
    monkeypatch.setattr(sv.tool_registry, "run_read", lambda u, t, p: _live(status="cancelled"))
    out = sv.verify_last_event(make_user(), {"last_created_event": _EVENT}, "is it still on?")
    assert "no longer exists" in out.lower()


def test_named_attendee_found(app, make_user, monkeypatch):
    monkeypatch.setattr(sv.tool_registry, "run_read",
                        lambda u, t, p: _live([{"email": "jagan.pon@company.ai", "response_status": "needsAction"}]))
    out = sv.verify_last_event(make_user(), {"last_created_event": _EVENT}, "did you invite Jagan?")
    assert "jagan.pon@company.ai" in out
    assert "invite list" in out.lower()


def test_named_attendee_not_found(app, make_user, monkeypatch):
    monkeypatch.setattr(sv.tool_registry, "run_read",
                        lambda u, t, p: _live([{"email": "someone.else@company.ai"}]))
    out = sv.verify_last_event(make_user(), {"last_created_event": _EVENT}, "did you invite Jagan?")
    assert "don't see jagan" in out.lower() or "may not have gone out" in out.lower()


def test_generic_existence_with_attendees(app, make_user, monkeypatch):
    monkeypatch.setattr(sv.tool_registry, "run_read",
                        lambda u, t, p: _live([{"email": "a@x.com"}, {"email": "b@x.com"}]))
    out = sv.verify_last_event(make_user(), {"last_created_event": _EVENT}, "is it done?")
    assert out.lower().startswith("yes")
    assert "2 attendee" in out


def test_uses_outlook_tool_for_microsoft_provider(app, make_user, monkeypatch):
    seen = {}
    def capture(u, tool, params):
        seen["tool"] = tool
        return _live()
    monkeypatch.setattr(sv.tool_registry, "run_read", capture)
    ms_event = {**_EVENT, "provider": "microsoft"}
    sv.verify_last_event(make_user(), {"last_created_event": ms_event}, "is it done?")
    assert seen["tool"] == "outlook_calendar_get_event"


# --- /collect integration ----------------------------------------------------

def test_collect_routes_status_check(app, make_user, monkeypatch):
    monkeypatch.setattr(sv.tool_registry, "run_read", lambda u, t, p: _live([{"email": "a@x.com"}]))
    # Prime a remembered event in the state's calendar_context.
    from app.automation import calendar_flow
    state = calendar_flow.state_with_calendar_context(None, {}, [], {"last_created_event": _EVENT})
    result = collect_service.collect(make_user(), app.config, "did you send it?", state=state)
    assert result["reply"] == "status_check"
    assert result["message"].lower().startswith("yes")
