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


def test_signin_creates_user_and_session(client, app, monkeypatch):
    state = gauth.create_state({"flow": "signin", "cv": "verifier"})
    monkeypatch.setattr(gauth, "exchange_code", lambda code, cv: {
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

    user = User.query.filter_by(google_subject_id="google-sub-123").first()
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
    monkeypatch.setattr(gauth, "exchange_code", lambda code, cv: {
        "access_token": "at", "refresh_token": "rt-secret-xyz",
        "expires_in": 3600, "scope": " ".join(scopes),
    })

    r = client.get(
        f"/api/google/oauth/callback?code=abc&state={state}",
        headers=auth_headers(user),
    )
    assert r.status_code == 302
    assert "connected=calendar" in r.headers["Location"]

    account = ConnectedAccount.query.filter_by(user_id=user.id).first()
    assert account is not None
    assert set(scopes).issubset(set(account.granted_scopes))
    # token stored encrypted, never in plaintext
    assert account.encrypted_refresh_token
    assert "rt-secret-xyz" not in account.encrypted_refresh_token
    from app.integrations.core import crypto
    assert crypto.decrypt(account.encrypted_refresh_token) == "rt-secret-xyz"


def test_connect_rejects_session_mismatch(client, app, make_user, auth_headers, monkeypatch):
    owner = make_user("owner@example.com", "sub-owner")
    attacker = make_user("attacker@example.com", "sub-attacker")
    state = gauth.create_state({
        "flow": "connect", "user_id": str(owner.id), "service": "calendar", "cv": "v",
    })
    monkeypatch.setattr(gauth, "exchange_code", lambda code, cv: {"access_token": "at", "scope": ""})

    # Attacker's session does not match the state's user_id.
    r = client.get(
        f"/api/google/oauth/callback?code=abc&state={state}",
        headers=auth_headers(attacker),
    )
    assert "connect_error=session_mismatch" in r.headers["Location"]
    assert ConnectedAccount.query.filter_by(user_id=owner.id).first() is None
