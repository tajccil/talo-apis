"""Multi-task orchestrator tests (LLM assist off — deterministic routing only,
same posture as test_collect_flow.py). Exercises the Task Planner + Dependency
Resolver + Engine directly, bypassing the Gemini-gated Intent Analyzer (that
part is a thin wrapper with nothing to unit-test deterministically — see
test_intent_analyzer_falls_back_without_llm for its one guarantee).
"""
from __future__ import annotations

import pytest

from app.automation import intent_schemas
from app.automation.orchestrator import (
    confirmation_registry,
    dependency_rules,
    engine,
    intent_analyzer,
    task_planner,
)
from app.integrations.core import registry as core_registry
from app.integrations.core.permission_policy import IntegrationError
from app.integrations.google import registry as google_registry
from app.integrations.microsoft import registry as ms_registry
from app.models.orchestration_run import (
    RUN_AWAITING_CONFIRMATION,
    RUN_AWAITING_INPUT,
    RUN_DONE,
    TASK_AWAITING_INPUT,
    TASK_DONE,
    TASK_FAILED,
    TASK_SKIPPED,
)


class _FakeConnector:
    """Stands in for a real connector: dispatches by action name to a canned
    callable, never touches a network."""

    def __init__(self, user, behaviors: dict):
        self.user = user
        self._behaviors = behaviors

    def execute_read_action(self, action, params=None):
        return self._call(action, params or {})

    def execute_approved_action(self, action, params=None, confirmed=False):
        return self._call(action, params or {})

    def prepare_write_action(self, action, params=None):
        return {"requires_confirmation": True, "preview": {}, "params": params or {}}

    def _call(self, action, params):
        fn = self._behaviors.get(action)
        if fn is None:
            raise IntegrationError(f"no fake behavior registered for '{action}'")
        return fn(params)


@pytest.fixture()
def fake_connectors(monkeypatch):
    """Patch every place the codebase resolves a connector (the core registry
    used by tool_registry.py, AND each provider registry used directly by
    calendar_flow.py's title->event_id resolution) to the same fake dispatch
    table, keyed by service_key -> {action_name: callable}.
    """
    behaviors_by_service: dict[str, dict] = {}

    def fake_get_connector(service_key, user):
        behaviors = behaviors_by_service.get(service_key)
        if behaviors is None:
            return None
        return _FakeConnector(user, behaviors)

    monkeypatch.setattr(core_registry, "get_connector", fake_get_connector)
    monkeypatch.setattr(google_registry, "get_connector", fake_get_connector)
    monkeypatch.setattr(ms_registry, "get_connector", fake_get_connector)
    return behaviors_by_service


def _connect_google(connect_account, user, *service_keys):
    from app.integrations.core import scope_registry
    scopes = [s for key in service_keys for s in scope_registry.scopes_for(key)]
    connect_account(user, scopes)


def _connect_microsoft(user, *service_keys):
    """Gmail is read-only now (see gmail_connector.py), so tests that need a
    generic WRITE mail task to exercise orchestrator mechanics (dependency
    ordering, confirmation flow, upstream-context passing) use Outlook Mail
    instead -- `connect_account` only ever creates a Google-provider row, so
    this builds a Microsoft one directly, mirroring test_outlook_mail.py."""
    from app.integrations.core import crypto, scope_registry
    from app.models import ConnectedAccount
    scopes = [s for key in service_keys for s in scope_registry.scopes_for(key)]
    return ConnectedAccount(
        user_id=str(user.id), provider="microsoft", provider_account_id="ms-oid-test",
        granted_scopes=scopes, connection_status="active",
        encrypted_refresh_token=crypto.encrypt("rt"),
    ).save()


# --- Task Planner -----------------------------------------------------------

def test_task_planner_routes_and_seeds_from_entities(app, make_user, connect_account):
    user = make_user()
    _connect_google(connect_account, user, "meet")
    _connect_microsoft(user, "outlook_mail")

    items = [
        {
            "summary": "create a video call meeting tomorrow at 4pm for 30 minutes titled Standup",
            "entities": {"title": "Standup", "startDate": "2099-06-25", "startTime": "16:00", "duration": 30},
        },
        {
            "summary": "send an email to john@example.com with subject Standup notes",
            "entities": {"to": ["john@example.com"], "subject": "Standup notes"},
        },
    ]
    tasks = task_planner.build_tasks(user, app.config, items)

    assert tasks[0]["tool"] == "meet_create_meeting"
    assert tasks[0]["collected"]["title"] == "Standup"
    assert tasks[0]["status"] == "pending"

    assert tasks[1]["tool"] == "outlook_mail_send_message"
    assert tasks[1]["collected"]["to"] == ["john@example.com"]
    assert tasks[1]["collected"]["subject"] == "Standup notes"


def test_task_planner_fails_unconnected_service_immediately(app, make_user):
    user = make_user()  # nothing connected
    items = [{"summary": "send an email to john@example.com", "entities": {"to": ["john@example.com"]}}]
    tasks = task_planner.build_tasks(user, app.config, items)
    assert tasks[0]["status"] == "failed"
    assert "connect" in tasks[0]["error"].lower()


# --- Dependency Resolver -----------------------------------------------------

def test_dependency_rules_orders_mail_after_meeting():
    tasks = [
        {"id": "a", "tool": "outlook_mail_send_message", "depends_on": []},
        {"id": "b", "tool": "meet_create_meeting", "depends_on": []},
        {"id": "c", "tool": "weather_current", "depends_on": []},  # unrelated, no dependency
    ]
    dependency_rules.infer_dependencies(tasks)
    by_id = {t["id"]: t for t in tasks}
    assert by_id["a"]["depends_on"] == ["b"]
    assert by_id["b"]["depends_on"] == []
    assert by_id["c"]["depends_on"] == []


def test_confirmation_registry_flags_cancel_and_delete_only():
    assert confirmation_registry.is_sensitive("calendar_cancel_event")
    assert confirmation_registry.is_sensitive("outlook_calendar_cancel_event")
    assert confirmation_registry.is_sensitive("tasks_delete_task")
    assert not confirmation_registry.is_sensitive("calendar_create_event")
    assert not confirmation_registry.is_sensitive("outlook_mail_send_message")


# --- Engine: end-to-end dependency + context passing ------------------------

def test_engine_runs_dependent_task_with_upstream_meeting_link(app, make_user, connect_account, fake_connectors):
    user = make_user()
    _connect_google(connect_account, user, "meet")
    _connect_microsoft(user, "outlook_mail")

    fake_connectors["meet"] = {
        "create_meeting": lambda p: {
            "status": "created", "event_id": "E1",
            "meeting_url": "https://meet.example/abc",
            "html_link": "https://cal.example/e1",
            "start": p.get("start"), "end": p.get("end"),
            "title": p.get("title"),
        },
    }
    sent = {}
    fake_connectors["outlook_mail"] = {
        "send_message": lambda p: (sent.update(p) or {"status": "sent", "message_id": "M1"}),
    }

    items = [
        {"summary": "create a video call meeting tomorrow at 4pm for 30 minutes titled Standup with john@example.com",
         "entities": {"title": "Standup", "startDate": "2099-06-25", "startTime": "16:00",
                      "duration": 30, "attendees": ["john@example.com"]}},
        {"summary": "send an email to john@example.com with subject Standup notes and body 'See you there'",
         "entities": {"to": ["john@example.com"], "subject": "Standup notes", "body": "See you there"}},
    ]
    tasks = task_planner.build_tasks(user, app.config, items)
    dependency_rules.infer_dependencies(tasks)
    run = engine.create_run(user, "create a meeting and email the agenda", None, tasks)
    run = engine.advance(user, app.config, run)

    by_tool = {t["tool"]: t for t in run.tasks}
    assert by_tool["meet_create_meeting"]["status"] == TASK_DONE
    # The mail task only becomes ready once its dependency is DONE, which
    # happens in this same advance() call since independent/ready tasks run
    # together — but mail_send depends on meeting_create, so it needed a
    # second round.
    assert run.status != RUN_DONE or by_tool["outlook_mail_send_message"]["status"] == TASK_DONE
    run = engine.advance(user, app.config, run)
    by_tool = {t["tool"]: t for t in run.tasks}
    assert by_tool["outlook_mail_send_message"]["status"] == TASK_DONE
    assert run.status == RUN_DONE

    # The real point of this test: the email actually carries the upstream
    # meeting's real join link and time, not a guess.
    assert "https://meet.example/abc" in sent["body"]
    assert "See you there" in sent["body"]


# --- Engine: sensitive tasks pause; independent siblings keep running -------

def test_engine_sensitive_task_pauses_while_independent_task_runs(app, make_user, connect_account, fake_connectors):
    user = make_user()
    _connect_google(connect_account, user, "calendar")  # weather itself needs no OAuth connection
    fake_connectors["weather"] = {"current": lambda p: {"summary": "Sunny", "temp_c": 25}}

    tasks = task_planner.build_tasks(user, app.config, [
        {"summary": "cancel the Standup meeting", "entities": {"title": "Standup"}},
        {"summary": "what's the weather in Bengaluru", "entities": {"location": "Bengaluru"}},
    ])
    dependency_rules.infer_dependencies(tasks)
    run = engine.create_run(user, "cancel the meeting and check the weather", None, tasks)
    run = engine.advance(user, app.config, run)

    by_tool = {t["tool"]: t for t in run.tasks}
    assert by_tool["calendar_cancel_event"]["status"] == "awaiting_confirmation"
    assert by_tool["weather_current"]["status"] == TASK_DONE
    assert run.status == RUN_AWAITING_CONFIRMATION


def test_engine_confirm_decline_skips_task_without_error(app, make_user, connect_account, fake_connectors):
    user = make_user()
    _connect_google(connect_account, user, "calendar")
    tasks = task_planner.build_tasks(user, app.config, [
        {"summary": "cancel the Standup meeting", "entities": {"title": "Standup"}},
    ])
    dependency_rules.infer_dependencies(tasks)
    run = engine.create_run(user, "cancel the meeting", None, tasks)
    run = engine.advance(user, app.config, run)
    task_id = run.tasks[0]["id"]

    run = engine.confirm(user, app.config, run, task_id, approved=False)
    assert run.tasks[0]["status"] == TASK_SKIPPED
    assert run.status == RUN_DONE


def test_engine_confirm_approve_then_executes(app, make_user, connect_account, fake_connectors):
    user = make_user()
    _connect_google(connect_account, user, "calendar")
    fake_connectors["calendar"] = {
        "list_events": lambda p: {"events": [{"id": "E9", "summary": "Standup"}], "count": 1},
        "cancel_event": lambda p: {"status": "cancelled", "event_id": p.get("event_id")},
    }
    tasks = task_planner.build_tasks(user, app.config, [
        {"summary": "cancel the Standup meeting", "entities": {"title": "Standup"}},
    ])
    dependency_rules.infer_dependencies(tasks)
    run = engine.create_run(user, "cancel the meeting", None, tasks)
    run = engine.advance(user, app.config, run)
    task_id = run.tasks[0]["id"]
    assert run.tasks[0]["status"] == "awaiting_confirmation"

    run = engine.confirm(user, app.config, run, task_id, approved=True)
    assert run.tasks[0]["status"] == TASK_DONE
    assert run.tasks[0]["result"]["event_id"] == "E9"
    assert run.status == RUN_DONE


# --- Engine: a failed task skips its dependents but not independent tasks --

def test_engine_failed_task_skips_dependents_but_not_siblings(app, make_user, connect_account, fake_connectors):
    user = make_user()
    _connect_google(connect_account, user, "meet")
    _connect_microsoft(user, "outlook_mail")
    fake_connectors["weather"] = {"current": lambda p: {"summary": "Sunny", "temp_c": 25}}

    def boom(_params):
        raise IntegrationError("Meet is down for maintenance.")

    fake_connectors["meet"] = {"create_meeting": boom}
    fake_connectors["outlook_mail"] = {"send_message": lambda p: {"status": "sent", "message_id": "M1"}}

    tasks = task_planner.build_tasks(user, app.config, [
        {"summary": "create a video call meeting tomorrow at 4pm for 30 minutes titled Standup with john@example.com",
         "entities": {"title": "Standup", "startDate": "2099-06-25", "startTime": "16:00", "duration": 30,
                      "attendees": ["john@example.com"]}},
        {"summary": "send an email to john@example.com with subject Standup notes and body hi",
         "entities": {"to": ["john@example.com"], "subject": "Standup notes", "body": "hi"}},
        {"summary": "what's the weather in Bengaluru", "entities": {"location": "Bengaluru"}},
    ])
    dependency_rules.infer_dependencies(tasks)
    run = engine.create_run(user, "create meeting, email agenda, check weather", None, tasks)
    run = engine.advance(user, app.config, run)
    run = engine.advance(user, app.config, run)  # let the now-skippable mail task resolve

    by_tool = {t["tool"]: t for t in run.tasks}
    assert by_tool["meet_create_meeting"]["status"] == TASK_FAILED
    assert by_tool["outlook_mail_send_message"]["status"] == TASK_SKIPPED
    assert by_tool["weather_current"]["status"] == TASK_DONE  # independent — unaffected
    assert run.status == RUN_DONE


# --- Engine: pause-and-collect a missing required detail --------------------

def _meet_missing_invitee_run(user, app):
    """A Meet with a full date/time/title but no invitee, plus an email that
    depends on it — the exact shape of the reported bug."""
    tasks = task_planner.build_tasks(user, app.config, [
        {"summary": "create a video call meeting today from 15:00 to 16:00 titled Client Meeting",
         "entities": {"title": "Client Meeting", "startDate": "2099-06-25", "startTime": "15:00",
                      "endTime": "16:00"}},
        {"summary": "send an email about the Client Meeting to john@example.com",
         "entities": {"to": ["john@example.com"], "subject": "Client Meeting", "body": "see you"}},
    ])
    dependency_rules.infer_dependencies(tasks)
    run = engine.create_run(user, "create a meet and email about it, today 3 to 4", None, tasks)
    return engine.advance(user, app.config, run)


def test_engine_pauses_for_missing_invitee_instead_of_failing(app, make_user, connect_account, fake_connectors):
    user = make_user()
    _connect_google(connect_account, user, "meet")
    _connect_microsoft(user, "outlook_mail")

    run = _meet_missing_invitee_run(user, app)

    meet = next(t for t in run.tasks if t["tool"] == "meet_create_meeting")
    # The bug was that this said TASK_FAILED; now it pauses and asks.
    assert meet["status"] == TASK_AWAITING_INPUT
    assert run.status == RUN_AWAITING_INPUT
    assert meet["questions"] and "field" in meet["questions"][0]
    assert "invite" in (meet.get("ask") or "").lower()
    # The dependent email must NOT be failed/skipped while we wait — it stays pending.
    email = next(t for t in run.tasks if t["tool"] == "outlook_mail_send_message")
    assert email["status"] not in (TASK_FAILED, TASK_SKIPPED)


def test_engine_provide_input_fills_gap_keeps_context_and_runs_dependent(app, make_user, connect_account, fake_connectors):
    user = make_user()
    _connect_google(connect_account, user, "meet")
    _connect_microsoft(user, "outlook_mail")

    created = {}
    fake_connectors["meet"] = {
        "create_meeting": lambda p: (created.update(p) or {
            "status": "created", "event_id": "E1", "meeting_url": "https://meet.example/xyz",
            "title": p.get("title"), "start": p.get("start"), "end": p.get("end"),
        }),
    }
    sent = {}
    fake_connectors["outlook_mail"] = {
        "send_message": lambda p: (sent.update(p) or {"status": "sent", "message_id": "M1"}),
    }

    run = _meet_missing_invitee_run(user, app)
    meet_id = next(t for t in run.tasks if t["tool"] == "meet_create_meeting")["id"]

    # Supply ONLY the missing invitee — the date/time/title were never re-asked.
    run = engine.provide_input(user, app.config, run, meet_id, "sara@acme.com")

    by_tool = {t["tool"]: t for t in run.tasks}
    assert by_tool["meet_create_meeting"]["status"] == TASK_DONE
    # Context kept: the meeting still carries the title + times from the first message.
    assert created["title"] == "Client Meeting"
    assert created["start"].endswith("15:00:00") or "15:00" in created["start"]
    assert "sara@acme.com" in created["attendees"]
    # And the dependent email ran off the now-completed meeting.
    run = engine.advance(user, app.config, run)
    assert {t["tool"]: t["status"] for t in run.tasks}["outlook_mail_send_message"] == TASK_DONE
    assert run.status == RUN_DONE


def test_engine_provide_input_still_missing_asks_only_for_remainder(app, make_user, connect_account, fake_connectors):
    user = make_user()
    _connect_google(connect_account, user, "meet")
    _connect_microsoft(user, "outlook_mail")

    run = _meet_missing_invitee_run(user, app)
    meet_id = next(t for t in run.tasks if t["tool"] == "meet_create_meeting")["id"]

    # A reply with no email address (the user's "conference meet") must not
    # complete the task or wipe context — it stays paused, still asking to invite.
    run = engine.provide_input(user, app.config, run, meet_id, "conference meet")

    meet = next(t for t in run.tasks if t["tool"] == "meet_create_meeting")
    assert meet["status"] == TASK_AWAITING_INPUT
    assert run.status == RUN_AWAITING_INPUT
    assert "invite" in (meet.get("ask") or "").lower()
    assert meet["collected"].get("title") == "Client Meeting"  # context preserved


def test_engine_provide_input_rejects_task_not_awaiting(app, make_user, connect_account, fake_connectors):
    user = make_user()
    _connect_google(connect_account, user, "meet")
    fake_connectors["meet"] = {
        "create_meeting": lambda p: {"status": "created", "event_id": "E1"},
    }
    tasks = task_planner.build_tasks(user, app.config, [
        {"summary": "create a meeting today from 15:00 to 16:00 titled Sync with sara@acme.com",
         "entities": {"title": "Sync", "startDate": "2099-06-25", "startTime": "15:00",
                      "endTime": "16:00", "attendees": ["sara@acme.com"]}},
    ])
    dependency_rules.infer_dependencies(tasks)
    run = engine.create_run(user, "create a meeting", None, tasks)
    run = engine.advance(user, app.config, run)
    done_id = run.tasks[0]["id"]
    assert run.tasks[0]["status"] == TASK_DONE

    with pytest.raises(IntegrationError):
        engine.provide_input(user, app.config, run, done_id, "sara@acme.com")


# --- Intent Analyzer: never regresses the single-task flow ------------------

def test_intent_analyzer_falls_back_to_single_task_without_llm(app):
    # No Gemini key configured in the test config -> llm_extractor.is_enabled()
    # is False -> analyze_intents() returns None -> exactly one task, always.
    items = intent_analyzer.analyze(app.config, "what's the weather in Bengaluru")
    assert len(items) == 1
    assert items[0]["summary"] == "what's the weather in Bengaluru"
