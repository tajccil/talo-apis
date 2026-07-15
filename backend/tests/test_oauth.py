import base64
import hashlib
from urllib.parse import parse_qsl, urlparse

import pytest

from app.auth.session import decode_session_token
from app.integrations.core import scope_registry
from app.integrations.google import auth as gauth
from app.models import ConnectedAccount, User


def _session_cookie_value(response):
    for header in response.headers.getlist("Set-Cookie"):
        if header.startswith("gah_session="):
            return header.split("gah_session=", 1)[1].split(";", 1)[0]
    return None


def test_callback_invalid_state(client):
    r = client.get("/api/google/oauth/callback?code=abc&state=not-a-valid-state")
    assert r.status_code == 302
    assert "auth_error=invalid_state" in r.headers["Location"]


def test_callback_missing_code(client):
    r = client.get("/api/google/oauth/callback?state=whatever")
    assert r.status_code == 302
    assert "auth_error=missing_code_or_state" in r.headers["Location"]


def test_login_google_reports_missing_oauth_config(client, app):
    app.config["GOOGLE_OAUTH_CLIENT_ID"] = ""

    r = client.get("/api/auth/login/google")

    assert r.status_code == 503
    data = r.get_json()
    assert data["error"] == "oauth_not_configured"
    assert "GOOGLE_OAUTH_CLIENT_ID" in data["missing_config"]


def test_mobile_signin_requires_id_token(client):
    r = client.post("/api/auth/google/mobile", json={})
    assert r.status_code == 400
    assert r.get_json()["error"] == "invalid_request"


def test_mobile_signin_rejects_invalid_token(client, monkeypatch):
    def _raise(_token):
        raise ValueError("bad")

    monkeypatch.setattr(gauth, "verify_id_token", _raise)

    r = client.post("/api/auth/google/mobile", json={"id_token": "not-a-real-token"})
    assert r.status_code == 401
    assert r.get_json()["error"] == "invalid_id_token"


def test_mobile_signin_creates_user_and_returns_bearer_token(client, monkeypatch):
    monkeypatch.setattr(gauth, "verify_id_token", lambda t: {
        "sub": "google-mobile-sub",
        "email": "mobile@example.com",
        "name": "Mobile User",
        "picture": "http://img/y.png",
        "iss": "https://accounts.google.com",
    })

    r = client.post("/api/auth/google/mobile", json={"id_token": "valid-token"})
    assert r.status_code == 200
    data = r.get_json()
    assert data["created"] is True
    assert data["user"]["email"] == "mobile@example.com"
    assert data["token"]


def test_login_google_rejects_unknown_return_to(client, app):
    app.config["ALLOWED_ORIGINS"] = ["http://127.0.0.1:8081"]
    r = client.get("/api/auth/login/google?return_to=http://evil.example/callback")
    assert r.status_code == 400
    assert r.get_json()["error"] == "invalid_return_to"


def _state_return_to(app, authorization_url: str) -> str | None:
    """Decode the `state` param of a built authorization_url back to its return_to."""
    query = dict(parse_qsl(urlparse(authorization_url).query))
    with app.test_request_context():
        return gauth.read_state(query["state"]).get("return_to")


def test_login_google_infers_return_to_from_origin_header(client, app):
    """No explicit return_to, but the frontend's Origin header is allow-listed --
    the shared client_redirect manager should capture it into the OAuth state so
    the callback can send the browser back to the right deployment (e.g. the
    shared dev domain or a split-domain production frontend), never a hardcoded
    FRONTEND_URL."""
    app.config["ALLOWED_ORIGINS"] = ["https://talo.cortexcraft.com"]
    r = client.get("/api/auth/login/google", headers={"Origin": "https://talo.cortexcraft.com"})
    assert r.status_code == 200
    authorization_url = r.get_json()["authorization_url"]
    assert _state_return_to(app, authorization_url) == "https://talo.cortexcraft.com"


def test_login_google_infers_return_to_from_referer_when_no_origin_header(client, app):
    app.config["ALLOWED_ORIGINS"] = ["https://talo.cortexcraft.com"]
    r = client.get(
        "/api/auth/login/google",
        headers={"Referer": "https://talo.cortexcraft.com/login?x=1"},
    )
    assert r.status_code == 200
    authorization_url = r.get_json()["authorization_url"]
    assert _state_return_to(app, authorization_url) == "https://talo.cortexcraft.com"


def test_login_google_ignores_disallowed_origin_header(client, app):
    """An Origin/Referer that isn't allow-listed must never leak into state --
    that would be an open redirect. Falls back to no return_to (FRONTEND_URL)."""
    app.config["ALLOWED_ORIGINS"] = ["https://talo.cortexcraft.com"]
    r = client.get("/api/auth/login/google", headers={"Origin": "https://evil.example"})
    assert r.status_code == 200
    authorization_url = r.get_json()["authorization_url"]
    assert _state_return_to(app, authorization_url) is None


def test_login_google_explicit_return_to_wins_over_origin_header(client, app):
    app.config["ALLOWED_ORIGINS"] = ["https://talo.cortexcraft.com", "http://localhost:8081"]
    r = client.get(
        "/api/auth/login/google?return_to=http://localhost:8081",
        headers={"Origin": "https://talo.cortexcraft.com"},
    )
    assert r.status_code == 200
    authorization_url = r.get_json()["authorization_url"]
    assert _state_return_to(app, authorization_url) == "http://localhost:8081"


def test_web_signin_redirects_to_return_to_with_token(client, app, monkeypatch):
    app.config["ALLOWED_ORIGINS"] = ["http://127.0.0.1:8081"]
    return_to = "http://127.0.0.1:8081/auth/callback"
    state = gauth.create_state({"flow": "signin", "cv": "verifier", "return_to": return_to})
    monkeypatch.setattr(gauth, "exchange_code", lambda code, cv, redirect_uri=None: {
        "access_token": "at", "id_token": "idtok", "refresh_token": "rt",
        "expires_in": 3600, "scope": "openid email profile",
    })
    monkeypatch.setattr(gauth, "verify_id_token", lambda t: {
        "sub": "google-web-sub", "email": "web@example.com", "name": "Web User",
        "picture": "http://img/x.png", "iss": "https://accounts.google.com",
    })

    r = client.get(f"/api/google/oauth/callback?code=abc&state={state}")
    assert r.status_code == 302
    location = r.headers["Location"]
    assert location.startswith(return_to)
    assert "token=" in location
    assert User.objects(google_subject_id="google-web-sub").first() is not None

    token = location.split("token=", 1)[1].split("&", 1)[0]
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.get_json()["user"]["email"] == "web@example.com"


def test_signin_creates_user_and_session(client, app, monkeypatch):
    state = gauth.create_state({"flow": "signin", "cv": "verifier"})
    monkeypatch.setattr(gauth, "exchange_code", lambda code, cv, redirect_uri=None: {
        "access_token": "at", "id_token": "idtok", "refresh_token": "rt",
        "expires_in": 3600, "scope": "openid email profile",
    })
    monkeypatch.setattr(gauth, "verify_id_token", lambda t: {
        "sub": "google-sub-123", "email": "alice@example.com", "name": "Alice",
        "picture": "http://img/x.png", "iss": "https://accounts.google.com",
    })

    r = client.get(f"/api/google/oauth/callback?code=abc&state={state}")
    assert r.status_code == 302
    assert "/dashboard" in r.headers["Location"]

    user = User.objects(google_subject_id="google-sub-123").first()
    assert user is not None and user.email == "alice@example.com"

    cookie = _session_cookie_value(r)
    assert cookie, "session cookie should be set on sign-in"
    claims = decode_session_token(cookie)
    assert claims and claims["sub"] == str(user.id)


def test_connect_saves_encrypted_token(client, app, make_user, auth_headers, monkeypatch):
    user = make_user()
    scopes = scope_registry.scopes_for("calendar")
    state = gauth.create_state({
        "flow": "connect", "user_id": str(user.id), "service": "calendar", "cv": "v",
    })
    monkeypatch.setattr(gauth, "exchange_code", lambda code, cv, redirect_uri=None: {
        "access_token": "at", "refresh_token": "rt-secret-xyz",
        "expires_in": 3600, "scope": " ".join(scopes),
    })

    r = client.get(
        f"/api/google/oauth/callback?code=abc&state={state}",
        headers=auth_headers(user),
    )
    assert r.status_code == 302
    assert "connected=calendar" in r.headers["Location"]

    account = ConnectedAccount.objects(user_id=str(user.id)).first()
    assert account is not None
    assert set(scopes).issubset(set(account.granted_scopes))
    assert account.encrypted_refresh_token
    assert "rt-secret-xyz" not in account.encrypted_refresh_token
    from app.integrations.core import crypto
    assert crypto.decrypt(account.encrypted_refresh_token) == "rt-secret-xyz"


def test_connect_with_return_to_redirects_mobile_client(client, app, make_user, monkeypatch):
    app.config["ALLOWED_ORIGINS"] = ["http://127.0.0.1:8081"]
    user = make_user()
    return_to = "http://127.0.0.1:8081/connect-apps"
    scopes = scope_registry.scopes_for("calendar")
    state = gauth.create_state({
        "flow": "connect",
        "user_id": str(user.id),
        "service": "calendar",
        "cv": "v",
        "return_to": return_to,
    })
    monkeypatch.setattr(gauth, "exchange_code", lambda code, cv, redirect_uri=None: {
        "access_token": "at", "refresh_token": "rt-secret-xyz",
        "expires_in": 3600, "scope": " ".join(scopes),
    })

    r = client.get(f"/api/google/oauth/callback?code=abc&state={state}")
    assert r.status_code == 302
    location = r.headers["Location"]
    assert location.startswith(return_to)
    assert "connected=calendar" in location
    assert "token=" in location
    assert ConnectedAccount.objects(user_id=str(user.id)).first() is not None


# --- Hardening / verification pass (US-E1-API-2) --------------------------
def test_authorization_url_uses_pkce_s256(app):
    """Every authorization URL carries a PKCE S256 challenge; the verifier is
    only inside the encrypted state, never in the URL."""
    url, state = gauth.build_authorization_url(flow="signin", scopes=["openid", "email"])
    query = dict(parse_qsl(urlparse(url).query))

    assert query["code_challenge_method"] == "S256"
    verifier = gauth.read_state(state)["cv"]
    assert verifier not in url  # the code_verifier is never exposed
    expected = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()
    ).rstrip(b"=").decode("ascii")
    assert query["code_challenge"] == expected


def test_authorization_url_never_exposes_client_secret(app, client):
    app.config["GOOGLE_OAUTH_CLIENT_SECRET"] = "super-secret-do-not-leak"
    url, _ = gauth.build_authorization_url(flow="signin", scopes=["openid"])
    assert "super-secret-do-not-leak" not in url
    # The login endpoint's response body must not carry the secret either.
    body = client.get("/api/auth/login/google").get_data(as_text=True)
    assert "super-secret-do-not-leak" not in body


def test_state_rejects_forged_or_expired_payload(app):
    # Forged/garbage state -> decryption fails.
    with pytest.raises(Exception):
        gauth.read_state("not-a-valid-encrypted-state")
    # Valid state but past its TTL -> rejected.
    state = gauth.create_state({"flow": "signin", "cv": "v"})
    app.config["OAUTH_STATE_TTL_SECONDS"] = -1  # any state is now already expired
    with pytest.raises(ValueError):
        gauth.read_state(state)


def test_oauth_rate_limit_enforced_at_5_per_minute():
    import os

    from app import create_app
    from app.config import TestConfig

    class RateLimitedConfig(TestConfig):
        RATELIMIT_ENABLED = True
        OAUTH_RATE_LIMIT = "5 per minute"
        GOOGLE_TOKEN_ENCRYPTION_KEY = os.environ["GOOGLE_TOKEN_ENCRYPTION_KEY"]

    app = create_app(RateLimitedConfig)
    with app.app_context():
        client = app.test_client()
        codes = [client.get("/api/auth/login/google").status_code for _ in range(6)]
        assert codes[-1] == 429  # 6th request within the minute is blocked
        from mongoengine.connection import get_db
        test_db = get_db()
        for coll in test_db.list_collection_names():
            test_db.drop_collection(coll)


def test_connect_rejects_session_mismatch(client, app, make_user, auth_headers, monkeypatch):
    owner = make_user("owner@example.com", "sub-owner")
    attacker = make_user("attacker@example.com", "sub-attacker")
    state = gauth.create_state({
        "flow": "connect", "user_id": str(owner.id), "service": "calendar", "cv": "v",
    })
    monkeypatch.setattr(gauth, "exchange_code", lambda code, cv, redirect_uri=None: {"access_token": "at", "scope": ""})

    # Attacker's session does not match the state's user_id.
    r = client.get(
        f"/api/google/oauth/callback?code=abc&state={state}",
        headers=auth_headers(attacker),
    )
    assert "connect_error=session_mismatch" in r.headers["Location"]
    assert ConnectedAccount.objects(user_id=str(owner.id)).first() is None
