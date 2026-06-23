import pytest

from app.integrations.core import scope_registry
from app.integrations.core.permission_policy import (
    MissingScopeError,
    NotConnectedError,
    OwnershipError,
)

GMAIL_READ = "https://www.googleapis.com/auth/gmail.readonly"
CAL_EVENTS = "https://www.googleapis.com/auth/calendar.events"


def test_user_without_connection_is_blocked(app, make_user):
    from app.integrations.google.calendar_connector import CalendarConnector

    user = make_user("a@example.com", "sub-a")
    with pytest.raises(NotConnectedError):
        CalendarConnector(user).validate_permissions()


def test_user_a_cannot_use_user_b_connection(app, make_user, connect_account):
    from app.integrations.google.gmail_connector import GmailConnector

    user_a = make_user("a@example.com", "sub-a")
    user_b = make_user("b@example.com", "sub-b")
    connect_account(user_b, scope_registry.scopes_for("gmail"))  # only B connects

    # A has no connection of their own -> blocked, cannot reach B's grant.
    with pytest.raises(NotConnectedError):
        GmailConnector(user_a).validate_permissions()


def test_missing_scope_rejected(app, make_user, connect_account):
    from app.integrations.google.gmail_connector import GmailConnector

    user = make_user()
    connect_account(user, [CAL_EVENTS])  # connected, but no Gmail scope
    with pytest.raises(MissingScopeError):
        GmailConnector(user).validate_permissions()


def test_workflow_ownership_enforced(app, make_user):
    from app.automation import workflow_service

    owner = make_user("owner@example.com", "sub-owner")
    other = make_user("other@example.com", "sub-other")
    wf = workflow_service.create_workflow(owner, name="Daily digest")

    with pytest.raises(OwnershipError):
        workflow_service.get_workflow(other, wf.id)


def test_audit_logs_are_isolated(client, app, make_user, auth_headers, monkeypatch):
    import app.integrations.google.maps_connector as mc
    from app.integrations.google.maps_connector import MapsConnector

    user_a = make_user("a@example.com", "sub-a")
    user_b = make_user("b@example.com", "sub-b")

    class Resp:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"places": []}

    monkeypatch.setattr(mc.requests, "post", lambda *a, **k: Resp())
    MapsConnector(user_a).execute_read_action("search_places", {"query": "x"})

    a_logs = client.get("/api/audit/logs", headers=auth_headers(user_a)).get_json()["logs"]
    b_logs = client.get("/api/audit/logs", headers=auth_headers(user_b)).get_json()["logs"]
    assert len(a_logs) >= 1
    assert len(b_logs) == 0
