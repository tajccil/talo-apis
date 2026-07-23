"""Outlook Calendar as a connectable service, alongside the Google ones.

The load-bearing rule: which consent screen a user sees is decided by the
*service's* provider, never by how they signed in. Connecting Outlook must never
send them to Google, a Google grant must never make Outlook look connected, and
"disconnect everything" must mean everything.
"""
from __future__ import annotations

import pytest

from app.integrations.core import crypto, registry, scope_registry
from app.integrations.core import permission_policy as pp
from app.integrations.microsoft import auth as ms_auth
from app.models import ConnectedAccount

CALENDARS_READ = "https://graph.microsoft.com/Calendars.Read"
CALENDARS_READWRITE = "https://graph.microsoft.com/Calendars.ReadWrite"


def _configure_ms(app):
    app.config["MICROSOFT_OAUTH_CLIENT_ID"] = "test-ms-client-id"
    app.config["MICROSOFT_OAUTH_CLIENT_SECRET"] = "test-ms-secret"


@pytest.fixture()
def connect_outlook(app):
    # Calendars.ReadWrite is now the required scope (it supersedes Read and
    # enables create/update/cancel); a plain Read grant reads as disconnected.
    def _connect(user, scopes=(CALENDARS_READWRITE, "offline_access")):
        return ConnectedAccount(
            user_id=str(user.id),
            provider="microsoft",
            provider_account_id="ms-oid-1",
            granted_scopes=list(scopes),
            connection_status="active",
            encrypted_refresh_token=crypto.encrypt("rt"),
        ).save()

    return _connect


# --- registry ------------------------------------------------------------
def test_core_registry_merges_both_providers():
    keys = registry.connector_keys()
    assert "gmail" in keys and "outlook_calendar" in keys


def test_outlook_connector_resolves_and_is_microsoft(make_user):
    connector = registry.get_connector("outlook_calendar", make_user())
    assert connector.provider == "microsoft"
    assert connector.service_key == "outlook_calendar"


def test_service_definition_requests_readwrite_microsoft():
    svc = scope_registry.get_service("outlook_calendar")
    assert svc.provider == scope_registry.MICROSOFT
    assert svc.requires_oauth is True
    # ReadWrite (supersedes Read) is what enables create/update/cancel; it is
    # the primary "connected" scope (required_scopes_for returns scopes[:1]).
    assert CALENDARS_READWRITE in svc.scopes
    assert scope_registry.required_scopes_for("outlook_calendar") == [CALENDARS_READWRITE]
    assert "offline_access" in svc.scopes


# --- the dashboard card --------------------------------------------------
def test_outlook_appears_as_a_card(client, app, make_user, auth_headers):
    response = client.get("/api/connections", headers=auth_headers(make_user()))
    cards = {c["service"]: c for c in response.get_json()["connections"]}

    assert "outlook_calendar" in cards
    card = cards["outlook_calendar"]
    assert card["label"] == "Outlook Calendar"
    assert card["provider"] == "microsoft"
    assert card["connected"] is False


def test_card_reports_connected_once_outlook_is_linked(client, app, make_user, auth_headers,
                                                       connect_outlook):
    user = make_user()
    connect_outlook(user)
    response = client.get("/api/connections", headers=auth_headers(user))
    cards = {c["service"]: c for c in response.get_json()["connections"]}

    assert cards["outlook_calendar"]["connected"] is True
    assert CALENDARS_READWRITE in cards["outlook_calendar"]["granted_scopes"]


def test_a_google_grant_does_not_make_outlook_look_connected(app, make_user, connect_account):
    """Separate providers, separate grants."""
    user = make_user()
    connect_account(user, ["https://www.googleapis.com/auth/calendar.events"])
    assert pp.has_service(user, "calendar") is True
    assert pp.has_service(user, "outlook_calendar") is False


def test_an_outlook_grant_does_not_make_google_calendar_look_connected(app, make_user,
                                                                      connect_outlook):
    user = make_user()
    connect_outlook(user)
    assert pp.has_service(user, "outlook_calendar") is True
    assert pp.has_service(user, "calendar") is False


# --- connect routes to the right provider --------------------------------
def test_connecting_outlook_goes_to_microsoft_not_google(client, app, make_user, auth_headers):
    from urllib.parse import parse_qs, urlparse

    _configure_ms(app)
    user = make_user()
    response = client.post("/api/connections/outlook_calendar/connect",
                           headers=auth_headers(user), json={})
    assert response.status_code == 200

    url = response.get_json()["authorization_url"]
    assert "login.microsoftonline.com" in url
    assert "accounts.google.com" not in url
    query = parse_qs(urlparse(url).query)
    assert query["login_hint"] == [user.email]
    assert query["prompt"] == ["select_account"]
    assert query["domain_hint"] == ["example.com"]


def test_connecting_gmail_still_goes_to_google(client, app, make_user, auth_headers):
    response = client.post("/api/connections/gmail/connect",
                           headers=auth_headers(make_user()), json={})
    url = response.get_json()["authorization_url"]
    assert "accounts.google.com" in url
    assert "login.microsoftonline.com" not in url


def test_connecting_outlook_reports_missing_microsoft_config(client, app, make_user, auth_headers):
    app.config["MICROSOFT_OAUTH_CLIENT_ID"] = ""
    response = client.post("/api/connections/outlook_calendar/connect",
                           headers=auth_headers(make_user()), json={})
    assert response.status_code == 503
    body = response.get_json()
    assert body["error"] == "oauth_not_configured"
    assert "Microsoft" in body["message"]
    assert "MICROSOFT_OAUTH_CLIENT_ID" in body["missing_config"]


def test_outlook_connect_rejects_a_foreign_return_to(client, app, make_user, auth_headers):
    _configure_ms(app)
    response = client.post("/api/connections/outlook_calendar/connect",
                           headers=auth_headers(make_user()),
                           json={"return_to": "https://evil.example.com/x"})
    assert response.status_code == 400


def test_outlook_capabilities_include_reads_and_writes(client, app, make_user, auth_headers):
    response = client.get("/api/connections/outlook_calendar/capabilities",
                          headers=auth_headers(make_user()))
    assert response.status_code == 200
    caps = {c["name"]: c for c in response.get_json()["capabilities"]}
    assert set(caps) == {"list_events", "create_event", "create_meeting",
                         "update_event", "cancel_event", "get_schedule", "get_event"}
    assert caps["list_events"]["mode"] == "read"
    assert caps["get_schedule"]["mode"] == "read"
    for name in ("create_event", "create_meeting", "update_event", "cancel_event"):
        assert caps[name]["mode"] == "write"


# --- disconnect / revoke -------------------------------------------------
def test_disconnecting_outlook_removes_the_microsoft_account(client, app, make_user, auth_headers,
                                                             connect_outlook, monkeypatch):
    user = make_user()
    connect_outlook(user)
    # revoke_account must not phone Google for a Microsoft grant.
    from app.integrations.core import token_manager
    monkeypatch.setattr(token_manager.requests, "post",
                        lambda *a, **k: pytest.fail("no upstream call for Microsoft"))

    response = client.post("/api/connections/outlook_calendar/disconnect",
                           headers=auth_headers(user))
    assert response.status_code == 200
    assert ConnectedAccount.objects(user_id=str(user.id), provider="microsoft").count() == 0


def test_disconnecting_outlook_leaves_the_google_grant_alone(client, app, make_user, auth_headers,
                                                             connect_outlook, connect_account,
                                                             monkeypatch):
    user = make_user()
    connect_account(user, ["https://www.googleapis.com/auth/gmail.readonly"])
    connect_outlook(user)
    from app.integrations.core import token_manager
    monkeypatch.setattr(token_manager.requests, "post", lambda *a, **k: None)

    client.post("/api/connections/outlook_calendar/disconnect", headers=auth_headers(user))

    assert ConnectedAccount.objects(user_id=str(user.id), provider="google").count() == 1
    assert pp.has_service(user, "gmail") is True


def test_account_revoke_removes_every_provider(client, app, make_user, auth_headers,
                                               connect_outlook, connect_account, monkeypatch):
    """'Disconnect everything' used to leave a live Microsoft grant behind."""
    user = make_user()
    connect_account(user, ["https://www.googleapis.com/auth/gmail.readonly"])
    connect_outlook(user)
    from app.integrations.core import token_manager
    monkeypatch.setattr(token_manager.requests, "post", lambda *a, **k: None)

    response = client.post("/api/connections/account/revoke", headers=auth_headers(user))
    assert response.status_code == 200
    assert response.get_json()["revoked"] == ["google", "microsoft"]
    assert ConnectedAccount.objects(user_id=str(user.id)).count() == 0


# --- automation ----------------------------------------------------------
def test_outlook_is_an_automation_tool(app):
    from app.automation import tool_registry

    spec = tool_registry.get_spec("outlook_calendar_list_events")
    assert spec is not None
    assert spec.mode == "read"
    assert spec.requires_confirmation is False


def test_outlook_tool_is_listed_by_the_api(client, app, make_user, auth_headers):
    response = client.get("/api/automation/tools", headers=auth_headers(make_user()))
    names = [t["name"] for t in response.get_json()["tools"]]
    assert "outlook_calendar_list_events" in names


def test_running_the_outlook_tool_without_a_connection_is_not_connected(app, make_user):
    from app.automation import tool_registry
    from app.integrations.core.permission_policy import NotConnectedError

    with pytest.raises(NotConnectedError):
        tool_registry.run_read(make_user(), "outlook_calendar_list_events", {})


def test_running_the_outlook_tool_reads_graph(app, make_user, connect_outlook, monkeypatch):
    from app.automation import tool_registry
    from app.integrations.microsoft import calendar_connector as graph

    user = make_user()
    connect_outlook(user)
    monkeypatch.setattr(graph, "list_events", lambda account, start, end: [
        {"id": "1", "title": "Standup", "provider": "microsoft"},
    ])

    result = tool_registry.run_read(user, "outlook_calendar_list_events", {})
    assert result["count"] == 1
    assert result["events"][0]["provider"] == "microsoft"


# --- scope normalisation -------------------------------------------------
def test_bare_graph_scopes_are_qualified(app):
    """Microsoft may echo 'Calendars.Read' unqualified; the registry stores the URI."""
    with app.test_request_context():
        granted = ms_auth.granted_scope_list({"scope": "openid Calendars.Read offline_access"})
    assert CALENDARS_READ in granted
    assert "openid" in granted and "offline_access" in granted


def test_already_qualified_scopes_are_untouched(app):
    with app.test_request_context():
        granted = ms_auth.granted_scope_list({"scope": f"openid {CALENDARS_READ}"})
    assert granted == ["openid", CALENDARS_READ]


def test_every_connection_card_declares_its_provider(client, app, make_user, auth_headers):
    """The frontend groups by provider; a missing one (maps/weather once did) breaks that."""
    response = client.get("/api/connections", headers=auth_headers(make_user()))
    for card in response.get_json()["connections"]:
        assert card.get("provider") in ("google", "microsoft"), card["service"]
