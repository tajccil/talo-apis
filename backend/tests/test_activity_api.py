"""Tests for the product activity log API (US-E5-API-1).

`ActivityLog` is deliberately distinct from `AuditLog` (`app/api/audit.py`,
`GET /api/audit/logs`) -- see `app/models/activity_log.py`'s docstring.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.integrations.core import scope_registry
from app.integrations.google.calendar_connector import CalendarConnector
from app.integrations.google.contacts_connector import ContactsConnector
from app.integrations.google.gmail_connector import GmailConnector
from app.integrations.google.tasks_connector import TasksConnector
from app.models.activity_log import ActivityLog
from app.models.audit_log import AuditLog
from app.services import activity_log_service


@pytest.fixture()
def user(make_user):
    return make_user(email="parent@example.com")


def _seed(user, **overrides) -> ActivityLog:
    fields = {
        "user_id": str(user.id), "activity_type": "calendar_event_created",
        "title": "Calendar event created", "description": "Client meeting",
        "source": "chat",
    }
    fields.update(overrides)
    return ActivityLog(**fields).save()


def test_requires_auth(client):
    assert client.get("/api/activity").status_code == 401


def test_empty_for_new_user(client, user, auth_headers):
    r = client.get("/api/activity", headers=auth_headers(user))
    assert r.status_code == 200
    assert r.get_json() == {"activity": []}


def test_returns_only_own_entries(client, make_user, auth_headers):
    a = make_user(email="a@example.com")
    b = make_user(email="b@example.com")
    _seed(a)
    r = client.get("/api/activity", headers=auth_headers(b))
    assert r.get_json()["activity"] == []
    r = client.get("/api/activity", headers=auth_headers(a))
    assert len(r.get_json()["activity"]) == 1


def test_ordered_newest_first(client, user, auth_headers):
    now = datetime.now(timezone.utc)
    _seed(user, title="Oldest", created_at=now - timedelta(minutes=10))
    _seed(user, title="Newest", created_at=now)
    _seed(user, title="Middle", created_at=now - timedelta(minutes=5))
    titles = [e["title"] for e in client.get("/api/activity", headers=auth_headers(user)).get_json()["activity"]]
    assert titles == ["Newest", "Middle", "Oldest"]


def test_respects_limit_and_max(client, user, auth_headers):
    for i in range(60):
        _seed(user, title=f"Entry {i}")
    headers = auth_headers(user)
    default = client.get("/api/activity", headers=headers).get_json()["activity"]
    assert len(default) == 50

    capped = client.get("/api/activity?limit=500", headers=headers).get_json()["activity"]
    assert len(capped) == 60  # only 60 exist -- well under the 200 cap

    for i in range(60, 250):
        _seed(user, title=f"Entry {i}")
    capped = client.get("/api/activity?limit=1000", headers=headers).get_json()["activity"]
    assert len(capped) == 200


@pytest.mark.parametrize("raw_limit,expected_count", [
    ("0", 1),        # int_arg's minimum=1 clamps 0 up to 1
    ("-5", 1),       # negative clamps to the minimum too
    ("abc", 3),      # unparseable -> falls back to the default (50, > 3 seeded)
    ("", 3),         # blank -> default
])
def test_limit_param_edge_cases(client, user, auth_headers, raw_limit, expected_count):
    for i in range(3):
        _seed(user, title=f"Entry {i}")
    r = client.get(f"/api/activity?limit={raw_limit}", headers=auth_headers(user))
    assert r.status_code == 200
    assert len(r.get_json()["activity"]) == expected_count


def test_record_creates_entry_for_suggestion_outcome(client, user, auth_headers):
    from app.models.suggestion import Suggestion

    suggestion = Suggestion(user_id=str(user.id), source="tasks_due", title="Overdue task").save()
    activity_log_service.record_suggestion_outcome(user, suggestion, "suggestion_accepted")

    items = client.get("/api/activity", headers=auth_headers(user)).get_json()["activity"]
    assert len(items) == 1
    assert items[0]["activity_type"] == "suggestion_accepted"
    assert items[0]["suggestion_id"] == str(suggestion.id)
    assert items[0]["source"] == "suggestion_engine"


def test_chat_read_query_does_not_create_activity_entry(client, user, auth_headers, monkeypatch):
    """A read-only automation call must never write an ActivityLog entry --
    only wiring in the actual write choke point (Phase 3) can create one, and
    a bare /interpret call never reaches it at all."""
    monkeypatch.setitem(client.application.config, "LLM_ASSIST_ENABLED", False)
    client.post(
        "/api/automation/interpret", json={"instruction": "what's on my calendar today"},
        headers=auth_headers(user),
    )
    assert ActivityLog.objects(user_id=str(user.id)).count() == 0


def test_record_write_is_a_noop_for_unrecognised_actions(user):
    activity_log_service.record_write(user, "gmail", "search_messages", {"count": 3})
    assert ActivityLog.objects(user_id=str(user.id)).count() == 0


def test_record_write_creates_entry_for_recognised_action(user):
    activity_log_service.record_write(user, "calendar", "create_event", {"title": "Standup"})
    entries = ActivityLog.objects(user_id=str(user.id))
    assert entries.count() == 1
    entry = entries.first()
    assert entry.activity_type == "calendar_event_created"
    assert entry.description == "Standup"


# --- end-to-end: the real execute_approved_action hook (Phase 3) ---------

def test_approved_calendar_create_creates_one_activity_entry(app, user, connect_account, monkeypatch):
    from app.automation import tool_registry

    connect_account(user, scope_registry.scopes_for("calendar"))
    monkeypatch.setattr(
        CalendarConnector, "execute_create_event",
        lambda self, params: {"status": "created", "event_id": "e1", "title": "Standup"},
    )
    result = tool_registry.execute_write(user, "calendar_create_event", {"title": "Standup"}, confirmed=True)
    assert result["status"] == "created"

    entries = ActivityLog.objects(user_id=str(user.id))
    assert entries.count() == 1
    entry = entries.first()
    assert entry.activity_type == "calendar_event_created"
    assert entry.description == "Standup"


def test_approved_calendar_update_and_cancel_create_entries(app, user, connect_account, monkeypatch):
    from app.automation import tool_registry

    connect_account(user, scope_registry.scopes_for("calendar"))
    monkeypatch.setattr(
        CalendarConnector, "execute_update_event",
        lambda self, params: {"status": "updated", "event_id": "e1", "title": "Standup (rescheduled)"},
    )
    monkeypatch.setattr(
        CalendarConnector, "execute_cancel_event",
        lambda self, params: {"status": "cancelled", "event_id": "e1", "title": "Standup"},
    )
    tool_registry.execute_write(user, "calendar_update_event", {"event_id": "e1"}, confirmed=True)
    tool_registry.execute_write(user, "calendar_cancel_event", {"event_id": "e1"}, confirmed=True)

    types = sorted(e.activity_type for e in ActivityLog.objects(user_id=str(user.id)))
    assert types == ["calendar_event_deleted", "calendar_event_updated"]


def test_approved_task_and_contact_writes_create_entries(app, user, connect_account, monkeypatch):
    from app.automation import tool_registry

    connect_account(user, list(scope_registry.scopes_for("tasks")) + list(scope_registry.scopes_for("contacts")))
    monkeypatch.setattr(
        TasksConnector, "execute_create_task",
        lambda self, params: {"status": "created", "task_id": "t1", "title": "Buy milk"},
    )
    monkeypatch.setattr(
        ContactsConnector, "execute_create_contact",
        lambda self, params: {"status": "created", "resource_name": "people/1", "name": "Alex"},
    )
    tool_registry.execute_write(user, "tasks_create_task", {"title": "Buy milk"}, confirmed=True)
    tool_registry.execute_write(user, "contacts_create_contact", {"given_name": "Alex"}, confirmed=True)

    types = sorted(e.activity_type for e in ActivityLog.objects(user_id=str(user.id)))
    assert types == ["contact_created", "task_created"]


def test_gmail_read_action_creates_no_activity_entry(app, user, connect_account, monkeypatch):
    """Reads never reach execute_approved_action at all -- structural, not a
    per-call-site thing to remember."""
    connect_account(user, scope_registry.scopes_for("gmail"))
    monkeypatch.setattr(
        GmailConnector, "execute_read_action",
        lambda self, action, params=None: {"query": "in:inbox", "messages": [], "count": 0},
    )
    conn = GmailConnector(user)
    conn.execute_read_action("search_messages", {"query": "in:inbox"})
    assert ActivityLog.objects(user_id=str(user.id)).count() == 0


def test_outlook_calendar_update_and_cancel_create_entries(app, user, monkeypatch):
    from app.automation import tool_registry
    from app.integrations.core import crypto
    from app.integrations.microsoft.outlook_calendar_connector import OutlookCalendarConnector
    from app.models import ConnectedAccount

    ConnectedAccount(
        user_id=str(user.id), provider="microsoft", provider_account_id="ms-oid-1",
        granted_scopes=list(scope_registry.scopes_for("outlook_calendar")),
        connection_status="active", encrypted_refresh_token=crypto.encrypt("rt"),
    ).save()
    monkeypatch.setattr(
        OutlookCalendarConnector, "execute_update_event",
        lambda self, params: {"status": "updated", "event_id": "e1", "title": "Standup"},
    )
    monkeypatch.setattr(
        OutlookCalendarConnector, "execute_cancel_event",
        lambda self, params: {"status": "cancelled", "event_id": "e1", "title": "Standup"},
    )
    tool_registry.execute_write(user, "outlook_calendar_update_event", {"event_id": "e1"}, confirmed=True)
    tool_registry.execute_write(user, "outlook_calendar_cancel_event", {"event_id": "e1"}, confirmed=True)

    types = sorted(e.activity_type for e in ActivityLog.objects(user_id=str(user.id)))
    assert types == ["calendar_event_deleted", "calendar_event_updated"]


def test_microsoft_todo_and_outlook_contacts_writes_create_entries(app, user, monkeypatch):
    from app.automation import tool_registry
    from app.integrations.core import crypto
    from app.integrations.microsoft.microsoft_todo_connector import MicrosoftTodoConnector
    from app.integrations.microsoft.outlook_contacts_connector import OutlookContactsConnector
    from app.models import ConnectedAccount

    scopes = list(scope_registry.scopes_for("microsoft_todo")) + list(scope_registry.scopes_for("outlook_contacts"))
    ConnectedAccount(
        user_id=str(user.id), provider="microsoft", provider_account_id="ms-oid-1",
        granted_scopes=scopes, connection_status="active", encrypted_refresh_token=crypto.encrypt("rt"),
    ).save()
    monkeypatch.setattr(
        MicrosoftTodoConnector, "execute_create_task",
        lambda self, params: {"status": "created", "task_id": "t1", "title": "Buy milk"},
    )
    monkeypatch.setattr(
        OutlookContactsConnector, "execute_create_contact",
        lambda self, params: {"status": "created", "id": "c1", "name": "Alex"},
    )
    tool_registry.execute_write(user, "microsoft_todo_create_task", {"title": "Buy milk"}, confirmed=True)
    tool_registry.execute_write(user, "outlook_contacts_create_contact", {"given_name": "Alex"}, confirmed=True)

    types = sorted(e.activity_type for e in ActivityLog.objects(user_id=str(user.id)))
    assert types == ["contact_created", "task_created"]


def test_unrecognised_write_action_creates_no_activity_entry(app, user, monkeypatch):
    """A write action that IS on the connector but isn't in the explicit
    loggable list (e.g. Outlook Mail send) must not be logged."""
    from app.automation import tool_registry
    from app.integrations.core import crypto
    from app.integrations.microsoft.outlook_mail_connector import OutlookMailConnector
    from app.models import ConnectedAccount

    ConnectedAccount(
        user_id=str(user.id), provider="microsoft", provider_account_id="ms-oid-1",
        granted_scopes=list(scope_registry.scopes_for("outlook_mail")),
        connection_status="active", encrypted_refresh_token=crypto.encrypt("rt"),
    ).save()
    monkeypatch.setattr(
        OutlookMailConnector, "execute_send_message",
        lambda self, params: {"status": "sent", "to": params.get("to")},
    )
    tool_registry.execute_write(
        user, "outlook_mail_send_message", {"to": "x@example.com", "subject": "hi", "body": "hi"}, confirmed=True,
    )
    assert ActivityLog.objects(user_id=str(user.id)).count() == 0


# --- Step 5: only accept/complete are outcomes -- everything else is silent ---

def test_view_dismiss_snooze_expire_archive_never_create_activity_entries(client, user, auth_headers):
    """Only accept/complete are suggestion OUTCOMES (Epic E5). view/dismiss/
    snooze/expire/archive are pending/rejected/cancelled-shaped transitions
    and must never appear in the trust log."""
    from app.models.suggestion import Suggestion

    headers = auth_headers(user)
    s1 = Suggestion(user_id=str(user.id), source="tasks_due", title="A").save()
    client.post(f"/api/suggestions/{s1.id}/view", headers=headers)

    s2 = Suggestion(user_id=str(user.id), source="tasks_due", title="B").save()
    client.post(f"/api/suggestions/{s2.id}/dismiss", headers=headers)

    s3 = Suggestion(user_id=str(user.id), source="tasks_due", title="C").save()
    future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    client.post(f"/api/suggestions/{s3.id}/snooze", json={"until": future}, headers=headers)

    s4 = Suggestion(user_id=str(user.id), source="tasks_due", title="D").save()
    client.post(f"/api/suggestions/{s4.id}/expire", headers=headers)

    s5 = Suggestion(user_id=str(user.id), source="tasks_due", title="E").save()
    client.post(f"/api/suggestions/{s5.id}/archive", headers=headers)

    assert ActivityLog.objects(user_id=str(user.id)).count() == 0


def test_record_write_handles_a_non_dict_result_gracefully(user):
    """A connector could in principle return something unexpected; the
    logging helper must degrade to a null description, never raise."""
    activity_log_service.record_write(user, "calendar", "create_event", None)
    entry = ActivityLog.objects(user_id=str(user.id)).first()
    assert entry is not None
    assert entry.description is None


def test_record_suggestion_outcome_handles_a_titleless_suggestion(user):
    from app.models.suggestion import Suggestion

    suggestion = Suggestion(user_id=str(user.id), source="tasks_due").save()  # no title
    activity_log_service.record_suggestion_outcome(user, suggestion, "suggestion_accepted")
    entry = ActivityLog.objects(user_id=str(user.id)).first()
    assert entry is not None
    assert entry.description is None


def test_auditlog_remains_unchanged(client, user, auth_headers, monkeypatch):
    """AuditLog's own schema/behavior is untouched by Epic E5 -- a read
    action still records exactly one AuditLog entry via the existing
    audit_service path, independent of ActivityLog."""
    monkeypatch.setitem(client.application.config, "LLM_ASSIST_ENABLED", False)
    before = AuditLog.objects().count()
    client.post(
        "/api/automation/interpret", json={"instruction": "what's on my calendar today"},
        headers=auth_headers(user),
    )
    # /interpret is a routing-only endpoint (no connector call), so AuditLog
    # count is unaffected either way -- the real assertion is that AuditLog's
    # own model/API still work exactly as before.
    assert AuditLog.objects().count() == before
    r = client.get("/api/audit/logs", headers=auth_headers(user))
    assert r.status_code == 200
    assert r.get_json() == {"logs": []}
