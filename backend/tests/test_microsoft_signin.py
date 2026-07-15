"""'Continue with Microsoft' — sign-in as an identity provider (not calendar connect).

All Microsoft HTTP is mocked. The distinctions that matter here are: sign-in
needs no session and no calendar scopes, it must not create a ConnectedAccount,
and it must LINK to an existing account by email rather than duplicating a
person or colliding on the unique-email index.
"""
import base64
import json
from urllib.parse import parse_qs, parse_qsl, urlparse

import pytest

from app.integrations.microsoft import auth as ms_auth
from app.models import ConnectedAccount
from app.models.user import User


def _configure_ms(app):
    app.config["MICROSOFT_OAUTH_CLIENT_ID"] = "test-ms-client-id"
    app.config["MICROSOFT_OAUTH_CLIENT_SECRET"] = "test-ms-secret"


def _id_token(**claims) -> str:
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return f"header.{payload}.sig"


def _tokens(**claims) -> dict:
    return {"access_token": "at", "id_token": _id_token(**claims), "scope": "openid email profile"}


def _signin_state(app, return_to=None, scopes=None):
    """Mirror what build_authorization_url really stores, scopes included."""
    with app.test_request_context():
        return ms_auth.create_state({
            "flow": ms_auth.FLOW_SIGNIN,
            "cv": "verifier",
            "return_to": return_to,
            "scopes": scopes if scopes is not None else ms_auth.SIGNIN_SCOPES,
        })


# --- starting the flow ---------------------------------------------------
def test_signin_requires_no_session(client, app):
    _configure_ms(app)
    assert client.get("/api/auth/signin/microsoft").status_code == 200


def test_signin_url_asks_only_for_identity_scopes(client, app):
    """A user proving who they are must not also hand over their calendar."""
    _configure_ms(app)
    url = client.get("/api/auth/signin/microsoft").get_json()["authorization_url"]
    scope = dict(parse_qsl(urlparse(url).query))["scope"]

    assert set(scope.split()) == {"openid", "email", "profile"}
    assert "Calendars.Read" not in scope
    assert "offline_access" not in scope


def test_signin_url_uses_pkce_and_state(client, app):
    _configure_ms(app)
    url = client.get("/api/auth/signin/microsoft").get_json()["authorization_url"]
    query = dict(parse_qsl(urlparse(url).query))
    assert query["code_challenge_method"] == "S256"
    assert query["state"]


def test_signin_reports_missing_config(client, app):
    app.config["MICROSOFT_OAUTH_CLIENT_ID"] = ""
    response = client.get("/api/auth/signin/microsoft")
    assert response.status_code == 503
    assert response.get_json()["error"] == "oauth_not_configured"


def test_signin_rejects_a_foreign_return_to(client, app):
    _configure_ms(app)
    response = client.get("/api/auth/signin/microsoft?return_to=https://evil.example.com/x")
    assert response.status_code == 400
    assert response.get_json()["error"] == "invalid_return_to"


def test_connect_flow_still_requires_a_user_id():
    with pytest.raises(ValueError):
        ms_auth.build_authorization_url(flow=ms_auth.FLOW_CONNECT, user_id=None)


# --- completing the flow -------------------------------------------------
def test_callback_creates_a_user_and_issues_a_session(client, app, monkeypatch):
    _configure_ms(app)
    monkeypatch.setattr(
        ms_auth, "exchange_code",
        lambda code, cv, scopes=None, redirect_uri=None: _tokens(oid="ms-oid-1", email="new@outlook.com", name="Ada"),
    )

    response = client.get(f"/api/microsoft/oauth/callback?code=abc&state={_signin_state(app)}")
    assert response.status_code == 302
    assert "signed_in=1" in response.headers["Location"]

    user = User.objects(microsoft_subject_id="ms-oid-1").first()
    assert user is not None
    assert user.email == "new@outlook.com"
    assert user.display_name == "Ada"
    assert user.last_login_at is not None


def test_signin_sets_the_session_cookie(client, app, monkeypatch):
    _configure_ms(app)
    monkeypatch.setattr(ms_auth, "exchange_code",
                        lambda code, cv, scopes=None, redirect_uri=None: _tokens(oid="ms-oid-1", email="c@outlook.com"))

    response = client.get(f"/api/microsoft/oauth/callback?code=abc&state={_signin_state(app)}")
    cookie_name = app.config["SESSION_COOKIE_NAME"]
    assert any(cookie_name in h for h in response.headers.getlist("Set-Cookie"))


def test_signin_does_not_create_a_connected_account(client, app, monkeypatch):
    """Sign-in grants no calendar access, so nothing should be stored to call Graph with."""
    _configure_ms(app)
    monkeypatch.setattr(ms_auth, "exchange_code",
                        lambda code, cv, scopes=None, redirect_uri=None: _tokens(oid="ms-oid-1", email="d@outlook.com"))

    client.get(f"/api/microsoft/oauth/callback?code=abc&state={_signin_state(app)}")
    assert ConnectedAccount.objects(provider="microsoft").count() == 0


def test_signing_in_twice_reuses_the_same_user(client, app, monkeypatch):
    _configure_ms(app)
    monkeypatch.setattr(ms_auth, "exchange_code",
                        lambda code, cv, scopes=None, redirect_uri=None: _tokens(oid="ms-oid-1", email="e@outlook.com"))

    for _ in range(2):
        client.get(f"/api/microsoft/oauth/callback?code=abc&state={_signin_state(app)}")
    assert User.objects(microsoft_subject_id="ms-oid-1").count() == 1


def test_signin_links_to_an_existing_account_with_the_same_email(client, app, monkeypatch):
    """A Google user signing in with Microsoft is the same person, not a duplicate."""
    existing = User(google_subject_id="g-sub", email="same@example.com", display_name="Ada").save()
    _configure_ms(app)
    monkeypatch.setattr(ms_auth, "exchange_code",
                        lambda code, cv, scopes=None, redirect_uri=None: _tokens(oid="ms-oid-9", email="same@example.com"))

    client.get(f"/api/microsoft/oauth/callback?code=abc&state={_signin_state(app)}")

    assert User.objects(email="same@example.com").count() == 1
    existing.reload()
    assert existing.microsoft_subject_id == "ms-oid-9"
    assert existing.google_subject_id == "g-sub"  # the Google identity survives


def test_signin_falls_back_to_preferred_username_for_work_accounts(client, app, monkeypatch):
    _configure_ms(app)
    monkeypatch.setattr(
        ms_auth, "exchange_code",
        lambda code, cv, scopes=None, redirect_uri=None: _tokens(oid="ms-oid-2", preferred_username="ada@corp.com"),
    )
    client.get(f"/api/microsoft/oauth/callback?code=abc&state={_signin_state(app)}")
    assert User.objects(microsoft_subject_id="ms-oid-2").first().email == "ada@corp.com"


def test_signin_synthesises_an_email_when_microsoft_sends_none(client, app, monkeypatch):
    """`email` is required and unique; a missing one must not break the save."""
    _configure_ms(app)
    monkeypatch.setattr(ms_auth, "exchange_code", lambda code, cv, scopes=None, redirect_uri=None: _tokens(oid="ms-oid-3"))
    client.get(f"/api/microsoft/oauth/callback?code=abc&state={_signin_state(app)}")
    assert User.objects(microsoft_subject_id="ms-oid-3").first().email == "ms-oid-3@microsoft.local"


def test_signin_without_an_id_token_fails_cleanly(client, app, monkeypatch):
    _configure_ms(app)
    monkeypatch.setattr(ms_auth, "exchange_code", lambda code, cv, scopes=None, redirect_uri=None: {"access_token": "at"})

    response = client.get(f"/api/microsoft/oauth/callback?code=abc&state={_signin_state(app)}")
    assert response.status_code == 302
    assert "auth_error=no_id_token" in response.headers["Location"]
    assert User.objects.count() == 0


def test_failed_token_exchange_reports_auth_error_not_connect_error(client, app, monkeypatch):
    """The error param must match the flow the user actually started."""
    _configure_ms(app)

    def boom(code, cv, scopes=None, redirect_uri=None):
        raise RuntimeError("upstream down")

    monkeypatch.setattr(ms_auth, "exchange_code", boom)
    response = client.get(f"/api/microsoft/oauth/callback?code=abc&state={_signin_state(app)}")
    assert "auth_error=token_exchange_failed" in response.headers["Location"]
    assert "connect_error" not in response.headers["Location"]


def test_signin_returns_web_frontend_to_its_own_origin_with_cookie(client, app, monkeypatch):
    """A web frontend is sent back to <its origin>/dashboard?signed_in=1 with a
    cookie -- honoring where the flow started, not the default FRONTEND_URL."""
    _configure_ms(app)
    app.config["ALLOWED_ORIGINS"] = ["https://talo.example.com"]
    app.config["FRONTEND_URL"] = "http://localhost:5173"
    monkeypatch.setattr(ms_auth, "exchange_code",
                        lambda code, cv, scopes=None, redirect_uri=None: _tokens(oid="ms-oid-4", email="f@outlook.com"))

    state = _signin_state(app, return_to="https://talo.example.com")
    response = client.get(f"/api/microsoft/oauth/callback?code=abc&state={state}")

    assert response.headers["Location"] == "https://talo.example.com/dashboard?signed_in=1"
    cookie_name = app.config["SESSION_COOKIE_NAME"]
    assert any(cookie_name in h for h in response.headers.getlist("Set-Cookie"))


def test_split_origin_full_roundtrip_me_returns_200_on_spa_origin(client, app, monkeypatch):
    """Same objective as the Google path, for Microsoft: OAuth success -> cookie
    stored -> the SPA's GET /api/auth/me on its own subdomain returns 200. With
    NO cookie-domain config, the cookie domain is AUTO-derived to the shared
    parent so the apis. callback's cookie is presented to the talo. SPA; a
    host-only cookie would 401 and bounce to login. This is the exact Microsoft
    bug (Google worked, Microsoft did not) fixed uniformly for both providers."""
    _configure_ms(app)
    app.config["ALLOWED_ORIGINS"] = ["https://talo.cortexcraft.com", "https://apis.talo.cortexcraft.com"]
    app.config["FRONTEND_URL_BY_HOST"] = {"apis.talo.cortexcraft.com": "https://talo.cortexcraft.com"}
    app.config["SESSION_COOKIE_DOMAIN"] = None  # exercise auto-derivation (prod default)
    monkeypatch.setattr(ms_auth, "exchange_code",
                        lambda code, cv, scopes=None, redirect_uri=None: _tokens(oid="ms-rt-oid", email="msrt@outlook.com"))

    state = _signin_state(app, return_to="https://talo.cortexcraft.com")
    cb = client.get(
        f"/api/microsoft/oauth/callback?code=abc&state={state}",
        base_url="https://apis.talo.cortexcraft.com",
    )
    assert cb.status_code == 302
    assert cb.headers["Location"] == "https://talo.cortexcraft.com/dashboard?signed_in=1"

    me = client.get("/api/auth/me", base_url="https://talo.cortexcraft.com")
    assert me.status_code == 200
    assert me.get_json()["user"]["email"] == "msrt@outlook.com"


def test_signin_honours_a_deep_link_return_to_and_passes_the_token(client, app, monkeypatch):
    """A native app (talofrontend://) can't hold a cookie, so it gets the token."""
    _configure_ms(app)
    return_to = "talofrontend://auth/callback"
    monkeypatch.setattr(ms_auth, "exchange_code",
                        lambda code, cv, scopes=None, redirect_uri=None: _tokens(oid="ms-oid-4", email="f@outlook.com"))

    state = _signin_state(app, return_to=return_to)
    response = client.get(f"/api/microsoft/oauth/callback?code=abc&state={state}")

    location = response.headers["Location"]
    assert location.startswith(return_to)
    assert parse_qs(urlparse(location).query)["token"][0]


def test_forged_signin_state_is_rejected(client, app):
    _configure_ms(app)
    response = client.get("/api/microsoft/oauth/callback?code=abc&state=forged")
    assert "connect_error=invalid_state" in response.headers["Location"]
    assert User.objects.count() == 0


def test_signin_redeems_the_code_with_only_the_scopes_it_consented_to(client, app, monkeypatch):
    """Regression: exchange_code hardcoded the connect scopes.

    Redeeming a sign-in code while asking for Calendars.Read makes Microsoft
    reject the exchange, because the code was never consented for it.
    """
    _configure_ms(app)
    seen = {}

    def capture(code, cv, scopes=None, redirect_uri=None):
        seen["scopes"] = scopes
        return _tokens(oid="ms-oid-5", email="g@outlook.com")

    monkeypatch.setattr(ms_auth, "exchange_code", capture)
    client.get(f"/api/microsoft/oauth/callback?code=abc&state={_signin_state(app)}")

    assert seen["scopes"] == ms_auth.SIGNIN_SCOPES
    assert "https://graph.microsoft.com/Calendars.Read" not in seen["scopes"]


def test_connect_redeems_the_code_with_the_calendar_scopes(client, app, make_user, monkeypatch):
    """The connect flow must still get offline_access + Calendars.ReadWrite."""
    _configure_ms(app)
    user = make_user()
    seen = {}

    def capture(code, cv, scopes=None, redirect_uri=None):
        seen["scopes"] = scopes
        return _tokens(oid="ms-oid-6", email="h@outlook.com")

    monkeypatch.setattr(ms_auth, "exchange_code", capture)
    monkeypatch.setattr(ms_auth, "account_identity", lambda t: ("ms-oid-6", "h@outlook.com"))
    with app.test_request_context():
        state = ms_auth.create_state(
            {"flow": ms_auth.FLOW_CONNECT, "user_id": str(user.id), "cv": "v",
             "scopes": ms_auth._scopes()}
        )

    client.get(f"/api/microsoft/oauth/callback?code=abc&state={state}")
    assert "https://graph.microsoft.com/Calendars.ReadWrite" in seen["scopes"]
    assert "offline_access" in seen["scopes"]


def test_signin_state_without_scopes_falls_back_to_signin_scopes(client, app, monkeypatch):
    """A state minted before scopes were recorded must not redeem as a connect."""
    _configure_ms(app)
    seen = {}

    def capture(code, cv, scopes=None, redirect_uri=None):
        seen["scopes"] = scopes
        return _tokens(oid="ms-oid-7", email="i@outlook.com")

    monkeypatch.setattr(ms_auth, "exchange_code", capture)
    state = _signin_state(app, scopes=[])  # falsy -> fallback path
    client.get(f"/api/microsoft/oauth/callback?code=abc&state={state}")

    assert seen["scopes"] == ms_auth.SIGNIN_SCOPES
