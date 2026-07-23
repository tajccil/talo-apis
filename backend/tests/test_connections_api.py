import app.integrations.core.token_manager as tm
from app.integrations.core import scope_registry
from app.models import ConnectedAccount

CAL = "https://www.googleapis.com/auth/calendar.events"
TASKS = "https://www.googleapis.com/auth/tasks"


def _ok_post(*a, **k):
    return type("R", (), {"status_code": 200})()


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.get_json()["status"] == "ok"


def test_requires_auth(client):
    assert client.get("/api/connections").status_code == 401


def test_list_connections_shows_all_cards(client, app, make_user, auth_headers):
    user = make_user()
    r = client.get("/api/connections", headers=auth_headers(user))
    assert r.status_code == 200
    services = {c["service"] for c in r.get_json()["connections"]}
    assert {"gmail", "contacts", "calendar", "tasks", "meet", "maps"} <= services


def test_connect_returns_authorization_url(client, app, make_user, auth_headers):
    from urllib.parse import parse_qs, urlparse

    user = make_user()
    r = client.post("/api/connections/calendar/connect", headers=auth_headers(user))
    data = r.get_json()
    assert data["requires_oauth"] is True
    assert "accounts.google.com" in data["authorization_url"]

    # incremental: only the calendar scopes are requested (decode the query param)
    query = parse_qs(urlparse(data["authorization_url"]).query)
    requested_scopes = set(query["scope"][0].split(" "))
    assert set(scope_registry.scopes_for("calendar")) <= requested_scopes
    assert not any("gmail" in s for s in requested_scopes)
    # Prefer the Talo-signed-in email; force account picker so Custom Tabs do not
    # silently continue with a different Google session on the phone.
    assert query["login_hint"] == [user.email]
    assert "select_account" in query["prompt"][0]
    assert "consent" in query["prompt"][0]
    # Workspace-style emails get hd= so Chrome's @gmail session is de-prioritized.
    assert query["hd"] == ["example.com"]
    assert data["native_connect_supported"] is True
    assert data["provider"] == "google"
    assert set(data["scopes"]) == set(scope_registry.scopes_for("calendar"))


def test_connect_gmail_user_skips_hd(client, app, make_user, auth_headers):
    from urllib.parse import parse_qs, urlparse

    user = make_user(email="person@gmail.com")
    r = client.post("/api/connections/calendar/connect", headers=auth_headers(user))
    query = parse_qs(urlparse(r.get_json()["authorization_url"]).query)
    assert query["login_hint"] == ["person@gmail.com"]
    assert "hd" not in query


def test_connect_reports_missing_oauth_config(client, app, make_user, auth_headers):
    user = make_user()
    app.config["GOOGLE_OAUTH_CLIENT_ID"] = ""

    r = client.post("/api/connections/calendar/connect", headers=auth_headers(user))

    assert r.status_code == 503
    data = r.get_json()
    assert data["error"] == "oauth_not_configured"
    assert "GOOGLE_OAUTH_CLIENT_ID" in data["missing_config"]


def test_per_service_disconnect_keeps_other_scopes(app, make_user, connect_account):
    from app.integrations.google.registry import get_connector

    user = make_user()
    connect_account(user, [CAL, TASKS])
    get_connector("tasks", user).disconnect()

    account = ConnectedAccount.objects(user_id=str(user.id)).first()
    assert account is not None
    assert TASKS not in account.granted_scopes
    assert CAL in account.granted_scopes


def test_disconnect_last_service_revokes(app, make_user, connect_account, monkeypatch):
    from app.integrations.google.registry import get_connector

    user = make_user()
    connect_account(user, [TASKS])
    monkeypatch.setattr(tm.requests, "post", _ok_post)
    get_connector("tasks", user).disconnect()
    assert ConnectedAccount.objects(user_id=str(user.id)).first() is None


def test_account_revoke_cleanup(client, app, make_user, auth_headers, connect_account, monkeypatch):
    user = make_user()
    connect_account(user, [CAL])
    monkeypatch.setattr(tm.requests, "post", _ok_post)
    r = client.post("/api/connections/account/revoke", headers=auth_headers(user))
    assert r.status_code == 200
    assert ConnectedAccount.objects(user_id=str(user.id)).first() is None
