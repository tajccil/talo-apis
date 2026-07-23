"""Microsoft Entra OAuth + Graph calendar read (US-E1-API-3).

All Graph/token HTTP is mocked — no real network. Credentials are a config
blocker, not a code blocker, so the flow targets the real Microsoft endpoints.
"""
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlparse

import pytest
import requests

from app.integrations.core import crypto
from app.integrations.core.permission_policy import UpstreamServiceError
from app.integrations.microsoft import auth as ms_auth
from app.integrations.microsoft import calendar_connector as mc
from app.models import ConnectedAccount


def _configure_ms(app):
    app.config["MICROSOFT_OAUTH_CLIENT_ID"] = "test-ms-client-id"
    app.config["MICROSOFT_OAUTH_CLIENT_SECRET"] = "test-ms-secret"


def _ms_account(user, refresh="ms-refresh-secret"):
    account = ConnectedAccount(
        user_id=str(user.id),
        provider="microsoft",
        provider_account_id="ms-oid-1",
        granted_scopes=["https://graph.microsoft.com/Calendars.Read"],
        connection_status="active",
        encrypted_refresh_token=crypto.encrypt(refresh),
    )
    account.save()
    return account


def test_microsoft_login_requires_auth(client, app):
    _configure_ms(app)
    r = client.get("/api/auth/login/microsoft")
    assert r.status_code == 401


def test_microsoft_login_redirects_with_pkce_and_state(client, app, make_user, auth_headers):
    _configure_ms(app)
    user = make_user()
    r = client.get("/api/auth/login/microsoft", headers=auth_headers(user))
    assert r.status_code == 200

    url = r.get_json()["authorization_url"]
    query = dict(parse_qsl(urlparse(url).query))
    assert query["code_challenge_method"] == "S256"
    assert query["code_challenge"]
    assert query["state"]
    assert "login.microsoftonline.com" in url
    assert "Calendars.Read" in query["scope"]
    assert query["login_hint"] == user.email
    assert query["prompt"] == "select_account"
    assert query["domain_hint"] == "example.com"


def test_microsoft_login_reports_missing_config(client, app, make_user, auth_headers):
    app.config["MICROSOFT_OAUTH_CLIENT_ID"] = ""
    r = client.get("/api/auth/login/microsoft", headers=auth_headers(make_user()))
    assert r.status_code == 503
    assert r.get_json()["error"] == "oauth_not_configured"


def test_microsoft_callback_rejects_invalid_state(client, app):
    _configure_ms(app)
    r = client.get("/api/microsoft/oauth/callback?code=abc&state=forged")
    assert r.status_code == 302
    assert "connect_error=invalid_state" in r.headers["Location"]


def test_microsoft_callback_validates_state_and_stores_connected_account(
    client, app, make_user, monkeypatch
):
    _configure_ms(app)
    user = make_user()
    state = ms_auth.create_state({
        "flow": "connect",
        "user_id": str(user.id),
        "service": "outlook_calendar",
        "cv": "verifier",
    })

    monkeypatch.setattr(ms_auth, "exchange_code", lambda code, cv, scopes=None, redirect_uri=None: {
        "access_token": "ms-access", "refresh_token": "ms-refresh-secret",
        "expires_in": 3600,
        "scope": "openid https://graph.microsoft.com/Calendars.ReadWrite offline_access",
        "id_token": "header.payload.sig",
    })
    monkeypatch.setattr(ms_auth, "account_identity", lambda tokens: ("ms-oid-1", "user@outlook.com"))

    r = client.get(f"/api/microsoft/oauth/callback?code=abc&state={state}")
    assert r.status_code == 302
    assert "connected=outlook_calendar" in r.headers["Location"]

    account = ConnectedAccount.objects(user_id=str(user.id), provider="microsoft").first()
    assert account is not None
    assert "https://graph.microsoft.com/Calendars.ReadWrite" in account.granted_scopes
    # Refresh token is stored encrypted, recoverable only with the Fernet key.
    assert "ms-refresh-secret" not in (account.encrypted_refresh_token or "")
    assert crypto.decrypt(account.encrypted_refresh_token) == "ms-refresh-secret"


def test_microsoft_callback_rejects_account_mismatch(
    client, app, make_user, monkeypatch
):
    _configure_ms(app)
    user = make_user(email="taj@cortexcraft.com")
    user.microsoft_subject_id = "ms-oid-correct"
    user.save()
    state = ms_auth.create_state({
        "flow": "connect",
        "user_id": str(user.id),
        "service": "outlook_calendar",
        "cv": "verifier",
        "return_to": "talofrontend://auth/callback",
    })
    monkeypatch.setattr(ms_auth, "exchange_code", lambda code, cv, scopes=None, redirect_uri=None: {
        "access_token": "ms-access",
        "refresh_token": "ms-refresh-secret",
        "expires_in": 3600,
        "scope": "openid https://graph.microsoft.com/Calendars.ReadWrite offline_access",
        "id_token": "header.payload.sig",
    })
    monkeypatch.setattr(
        ms_auth, "account_identity", lambda tokens: ("ms-oid-wrong", "other@outlook.com")
    )

    r = client.get(f"/api/microsoft/oauth/callback?code=abc&state={state}")
    assert r.status_code == 302
    assert "connect_error=microsoft_account_mismatch" in r.headers["Location"]
    assert ConnectedAccount.objects(user_id=str(user.id), provider="microsoft").first() is None


def test_microsoft_teams_callback_fails_when_chat_scopes_missing(
    client, app, make_user, monkeypatch
):
    """Microsoft may redeem the code without granting admin-only Teams scopes.

    Native then used to show 'Not linked yet' because connected=microsoft was
    returned while listConnections still had microsoft_teams.connected=false.
    """
    _configure_ms(app)
    user = make_user()
    return_to = "talofrontend://auth/callback"
    state = ms_auth.create_state({
        "flow": "connect",
        "user_id": str(user.id),
        "service": "microsoft_teams",
        "cv": "verifier",
        "return_to": return_to,
    })

    # Token looks successful but only carries calendar scopes (no Chat.Read).
    monkeypatch.setattr(ms_auth, "exchange_code", lambda code, cv, scopes=None, redirect_uri=None: {
        "access_token": "ms-access", "refresh_token": "ms-refresh-secret",
        "expires_in": 3600,
        "scope": "openid https://graph.microsoft.com/Calendars.ReadWrite offline_access",
        "id_token": "header.payload.sig",
    })
    monkeypatch.setattr(ms_auth, "account_identity", lambda tokens: ("ms-oid-1", "user@outlook.com"))

    r = client.get(f"/api/microsoft/oauth/callback?code=abc&state={state}")
    assert r.status_code == 302
    location = r.headers["Location"]
    assert location.startswith(return_to)
    assert "connect_error=teams_admin_consent_required" in location
    assert "connected=" not in location

    account = ConnectedAccount.objects(user_id=str(user.id), provider="microsoft").first()
    assert account is not None  # other MS scopes may still be stored
    assert "https://graph.microsoft.com/Chat.Read" not in (account.granted_scopes or [])


def test_list_events_returns_read_only_metadata(app, make_user, monkeypatch):
    mc._breaker.reset()
    user = make_user()
    account = _ms_account(user)
    monkeypatch.setattr(ms_auth, "refresh_access_token", lambda rt: {"access_token": "at"})

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"value": [{
                "id": "m1", "subject": "Outlook Sync",
                "start": {"dateTime": "2026-07-11T09:00:00.0000000", "timeZone": "UTC"},
                "end": {"dateTime": "2026-07-11T09:30:00.0000000", "timeZone": "UTC"},
                "location": {"displayName": "HQ"},
            }]}

    monkeypatch.setattr(mc.requests, "get", lambda *a, **k: Resp())

    start = datetime(2026, 7, 11, tzinfo=timezone.utc)
    end = datetime(2026, 7, 12, tzinfo=timezone.utc)
    events = mc.list_events(account, start, end)
    assert len(events) == 1
    assert events[0]["title"] == "Outlook Sync"
    assert events[0]["provider"] == "microsoft"
    assert events[0]["start_time"].startswith("2026-07-11T09:00")
    assert events[0]["location"] == "HQ"


def test_graph_call_times_out_after_10s(app, make_user, monkeypatch):
    mc._breaker.reset()
    user = make_user()
    account = _ms_account(user)
    monkeypatch.setattr(ms_auth, "refresh_access_token", lambda rt: {"access_token": "at"})

    captured = {}

    def _hanging_get(*args, **kwargs):
        captured["timeout"] = kwargs.get("timeout")
        raise requests.exceptions.Timeout("simulated hang")

    monkeypatch.setattr(mc.requests, "get", _hanging_get)

    with pytest.raises(UpstreamServiceError):
        mc.list_events(account, "2026-07-11T00:00:00Z", "2026-07-12T00:00:00Z")
    # The Graph call is bounded at 10s so it can't hang the request/aggregation.
    assert captured["timeout"] == mc.GRAPH_TIMEOUT_SECONDS == 10
