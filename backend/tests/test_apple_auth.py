"""Sign in with Apple token exchange (US-E1-API-4).

JWKS verification is mocked (no live network); tests drive the route's
find/create/link behavior and error handling.
"""
from app.auth import apple_auth
from app.models import User


def _configure_apple(app):
    app.config["APPLE_CLIENT_ID"] = "online.dancesing.talo"


def test_apple_mobile_requires_identity_token(client, app):
    _configure_apple(app)
    r = client.post("/api/auth/apple/mobile", json={})
    assert r.status_code == 400
    assert r.get_json()["error"] == "invalid_request"


def test_apple_mobile_not_configured(client, app):
    app.config["APPLE_CLIENT_ID"] = ""
    r = client.post("/api/auth/apple/mobile", json={"identity_token": "x"})
    assert r.status_code == 503
    assert r.get_json()["error"] == "apple_not_configured"


def test_apple_mobile_login_creates_user_and_session(client, app, monkeypatch):
    _configure_apple(app)
    monkeypatch.setattr(apple_auth, "verify_apple_identity_token",
                        lambda t: {"sub": "apple-sub-1", "email": "ipad@example.com"})

    r = client.post("/api/auth/apple/mobile", json={"identity_token": "valid"})
    assert r.status_code == 200
    body = r.get_json()
    assert body["created"] is True
    assert body["token"]
    assert body["user"]["email"] == "ipad@example.com"
    assert User.objects(apple_subject_id="apple-sub-1").first() is not None


def test_apple_mobile_login_rejects_invalid_token(client, app, monkeypatch):
    _configure_apple(app)

    def _raise(_t):
        raise ValueError("bad token")

    monkeypatch.setattr(apple_auth, "verify_apple_identity_token", _raise)
    r = client.post("/api/auth/apple/mobile", json={"identity_token": "forged"})
    assert r.status_code == 401
    assert r.get_json()["error"] == "invalid_identity_token"
    assert User.objects().count() == 0


def test_apple_mobile_login_matches_existing_user_by_email(client, app, make_user, monkeypatch):
    _configure_apple(app)
    existing = make_user(email="shared@example.com")  # e.g. a Google account
    before = User.objects().count()
    monkeypatch.setattr(apple_auth, "verify_apple_identity_token",
                        lambda t: {"sub": "apple-sub-2", "email": "shared@example.com"})

    r = client.post("/api/auth/apple/mobile", json={"identity_token": "valid"})
    assert r.status_code == 200
    assert r.get_json()["created"] is False
    # Linked to the existing account — no duplicate user created.
    assert User.objects().count() == before
    existing.reload()
    assert existing.apple_subject_id == "apple-sub-2"


def test_apple_mobile_login_returning_user_without_email(client, app, monkeypatch):
    """Apple omits email on repeat logins; match by sub and still issue a session."""
    _configure_apple(app)
    monkeypatch.setattr(apple_auth, "verify_apple_identity_token",
                        lambda t: {"sub": "apple-sub-3", "email": "first@example.com"})
    client.post("/api/auth/apple/mobile", json={"identity_token": "first"})

    monkeypatch.setattr(apple_auth, "verify_apple_identity_token",
                        lambda t: {"sub": "apple-sub-3"})  # no email this time
    r = client.post("/api/auth/apple/mobile", json={"identity_token": "second"})
    assert r.status_code == 200
    assert r.get_json()["created"] is False
    assert User.objects(apple_subject_id="apple-sub-3").count() == 1
