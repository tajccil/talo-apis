"""Regression: Tasks vs Contacts priority, contact phone create, task reminders,
pending-intent confirm replies."""
from __future__ import annotations

from datetime import datetime

from app.automation import (
    collect_service as cs,
    domain_router,
    intent_schemas,
    reminder_resolution,
    slot_filler,
)
from app.integrations.core import crypto, scope_registry
from app.integrations.google.contacts_connector import ContactsConnector
from app.integrations.google.tasks_connector import TasksConnector
from app.models import ConnectedAccount

NOW = datetime(2026, 7, 22, 17, 0)


def test_add_new_task_never_contacts(app):
    with app.app_context():
        for msg in (
            "Add a new task",
            "create task",
            "new task",
            "make a task",
            "start a task called Gym",
        ):
            assert domain_router.classify(msg) == "tasks", msg
            assert cs._detect_tool(app.config, msg) == "tasks_create_task", msg


def test_contact_create_extracts_name_and_phone():
    out = slot_filler.extract_contact_create(
        "add a contact with jagan 6655443322", {}, [],
    )
    assert out.get("given_name", "").lower() == "jagan"
    assert "6655443322" in (out.get("phone") or "").replace(" ", "")
    assert "email" not in out or not out["email"]


def test_contact_create_email_not_required_when_phone_present():
    schema = intent_schemas.resolve("contacts_create_contact")
    collected = {"given_name": "Jagan", "phone": "6655443322"}
    assert schema.is_complete(collected)
    assert schema.missing_requirements(collected) == []
    # Name alone is also enough (Google Contacts allows it).
    assert schema.is_complete({"given_name": "Jagan"})


def test_contact_create_collects_phone_end_to_end(app, make_user, monkeypatch):
    with app.app_context():
        user = make_user()
        ConnectedAccount(
            user_id=str(user.id), provider="google",
            provider_account_id=user.google_subject_id,
            granted_scopes=list(scope_registry.scopes_for("contacts")),
            connection_status="active", encrypted_refresh_token=crypto.encrypt("r"),
        ).save()
        calls = []
        from app.automation import execution_policy
        monkeypatch.setattr(
            execution_policy, "run",
            lambda user, tool, payload, confirmed=False: calls.append((tool, payload))
            or {"status": "ok", "result": {"resource_name": "people/1"}},
        )
        monkeypatch.setattr(
            ContactsConnector, "execute_read_action",
            lambda s, a, p=None: {"contacts": []},
        )
        r = cs.collect(
            user, app.config, "add a contact with jagan 6655443322",
            state={}, now=NOW,
        )
        assert r.get("complete") is True or r.get("executed") is True or r.get("reply") == "executed"
        # Must not be stuck asking for email.
        assert r.get("ask") is None or "email" not in (r.get("ask") or "").lower()
        if calls:
            assert calls[0][0] == "contacts_create_contact"
            assert calls[0][1].get("given_name", "").lower() == "jagan"
            assert "6655443322" in str(calls[0][1].get("phone", "")).replace(" ", "")


def test_reminder_binds_to_recent_task(app):
    ctx = {"last_created_task": {"id": "t1", "title": "Gym", "task_list_id": "@default"}}
    assert reminder_resolution.resolve("set reminder for 5pm", ctx) == reminder_resolution.TASK_REMINDER
    assert reminder_resolution.resolve("remind me at 5", ctx) == reminder_resolution.TASK_REMINDER
    assert reminder_resolution.resolve("set remainder for the 5pm", ctx) == reminder_resolution.TASK_REMINDER


def test_reminder_clarifies_when_task_and_event_active():
    ctx = {
        "last_created_task": {"id": "t1", "title": "Gym"},
        "last_created_event": {"id": "e1", "title": "Lunch", "start": {"dateTime": "2026-07-22T13:00:00"}},
    }
    assert reminder_resolution.resolve("set reminder for 5pm", ctx) == reminder_resolution.CLARIFY_REMINDER


def test_remind_me_to_subject_stays_calendar_reminder():
    ctx = {"last_created_task": {"id": "t1", "title": "Gym"}}
    assert reminder_resolution.resolve("remind me to call mom at 5", ctx) == "create_reminder"


def test_add_it_is_affirmation_not_reclassified():
    for phrase in ("add it", "yes", "okay", "do it", "continue", "sure"):
        assert slot_filler.is_affirmation(phrase), phrase
        assert cs._looks_like_confirm_answer(phrase), phrase
        assert domain_router.classify(phrase) is None, phrase


def test_mid_collection_confirm_does_not_switch_domain(app, make_user, connect_account, monkeypatch):
    """While collecting a calendar event, confirm replies must stay on that
    pending intent — never re-route to contacts/tasks/email."""
    with app.app_context():
        user = make_user()
        connect_account(user, scope_registry.scopes_for("calendar"))
        monkeypatch.setitem(app.config, "KNOWLEDGE_SYNC_ENABLED", False)
        state = {
            "intent": "create_calendar_event",
            "collected": {"title": "Dinner", "startDate": "2026-07-23"},
            "asked": ["startTime"],
        }
        for phrase in ("add it", "yes", "okay", "do it"):
            r = cs.collect(user, app.config, phrase, state=dict(state), now=NOW)
            assert r.get("intent") == "create_calendar_event", (phrase, r)
            assert r.get("tool") in (None, "calendar_create_event"), (phrase, r)
            # Still incomplete (no time) — must not have jumped domains.
            assert r.get("complete") is not True or r.get("executed") is not True
            collected = (r.get("state") or {}).get("collected") or r.get("collected") or {}
            assert (collected.get("title") or "").lower() == "dinner", (phrase, r)


def test_pending_action_resumes_on_add_it(app, make_user, connect_account, monkeypatch):
    """After a topic switch stashes a create, 'add it' resumes that action."""
    from app.models.conversation import Conversation
    with app.app_context():
        user = make_user()
        connect_account(
            user,
            scope_registry.scopes_for("calendar") + scope_registry.scopes_for("gmail"),
        )
        monkeypatch.setitem(app.config, "KNOWLEDGE_SYNC_ENABLED", False)
        conv = Conversation(user_id=str(user.id)).save()
        cid = str(conv.id)
        cs._remember_pending_action(
            cid, "create_calendar_event",
            {"title": "Dinner", "startDate": "2026-07-23"},
            ["startTime"],
        )
        r = cs.collect(
            user, app.config, "add it", state={}, now=NOW, conversation_id=cid,
        )
        assert r.get("intent") == "create_calendar_event", r
        collected = (r.get("state") or {}).get("collected") or {}
        assert (collected.get("title") or "").lower() == "dinner", r


def test_task_then_reminder_executes_on_task(app, make_user, monkeypatch):
    with app.app_context():
        user = make_user()
        ConnectedAccount(
            user_id=str(user.id), provider="google",
            provider_account_id=user.google_subject_id,
            granted_scopes=list(scope_registry.scopes_for("tasks")),
            connection_status="active", encrypted_refresh_token=crypto.encrypt("r"),
        ).save()
        calls = []
        from app.automation import execution_policy

        def fake_run(user, tool, payload, confirmed=False):
            calls.append((tool, payload))
            if tool == "tasks_create_task":
                return {"status": "ok", "result": {
                    "task_id": "tGym", "title": payload.get("title") or "Gym",
                    "task_list_id": "@default",
                }}
            return {"status": "ok", "result": {"task_id": payload.get("task_id"), "due": payload.get("due")}}

        monkeypatch.setattr(execution_policy, "run", fake_run)
        monkeypatch.setattr(
            TasksConnector, "execute_read_action",
            lambda s, a, p=None: {"tasks": []},
        )
        r1 = cs.collect(user, app.config, "add a task Gym", state={}, now=NOW)
        assert r1.get("executed") or r1.get("complete")
        state = r1.get("state") or {}
        ctx = (state.get("calendar_context") or {})
        # Seed memory if execute path stored it
        if not ctx.get("last_created_task"):
            ctx["last_created_task"] = {"id": "tGym", "title": "Gym", "task_list_id": "@default"}
            state = {"calendar_context": ctx}
        r2 = cs.collect(
            user, app.config, "set reminder for 5pm", state=state, now=NOW,
        )
        assert r2.get("reply") == "task_reminder"
        assert "calendar" not in (r2.get("message") or "").lower() or "task" in (r2.get("message") or "").lower()
        assert any(c[0] == "tasks_update_task" and c[1].get("due") for c in calls)
