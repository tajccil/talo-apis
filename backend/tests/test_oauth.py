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


def test_web_signin_redirects_to_return_to_with_token(client, app, monkeypatch):
    app.config["ALLOWED_ORIGINS"] = ["http://127.0.0.1:8081"]
    return_to = "http://127.0.0.1:8081/auth/callback"
    state = gauth.create_state({"flow": "signin", "cv": "verifier", "return_to": return_to})
    monkeypatch.setattr(gauth, "exchange_code", lambda code, cv: {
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
    monkeypatch.setattr(gauth, "exchange_code", lambda code, cv: {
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
    assert ConnectedAccount.objects(user_id=str(owner.id)).first() is None
