"""Email/password registration, login, lockout, and reset (US-E1-API-1)."""
from datetime import timedelta

from app.auth import password_service
from app.models import User
from app.models.types import utcnow

VALID_PW = "correcthorsebattery"  # >= 12 chars, not breached (check disabled in tests)


def _register(client, email="new@example.com", password=VALID_PW):
    return client.post("/api/auth/register", json={"email": email, "password": password})


def test_register_creates_account_and_session(client):
    r = _register(client)
    assert r.status_code == 201
    body = r.get_json()
    assert body["token"]
    assert body["user"]["email"] == "new@example.com"
    row = User.objects(email="new@example.com").first()
    assert row is not None and row.has_password
    # The hash is never a public field.
    assert "password_hash" not in body["user"]


def _session_cookie(app, response):
    name = app.config["SESSION_COOKIE_NAME"]
    return any(name in h for h in response.headers.getlist("Set-Cookie"))


def test_register_sets_the_session_cookie(client, app):
    """The browser SPA is cookie-based, so register must set the httpOnly cookie."""
    r = _register(client, email="cookie1@example.com")
    assert _session_cookie(app, r)


def test_login_sets_the_session_cookie(client, app):
    _register(client, email="cookie2@example.com")
    r = client.post("/api/auth/login", json={"email": "cookie2@example.com", "password": VALID_PW})
    assert r.status_code == 200
    assert _session_cookie(app, r)


def test_cookie_from_register_authenticates_me(client, app):
    """End to end: after register, the cookie alone (no Bearer) authorises /me."""
    _register(client, email="cookie3@example.com")  # test client keeps the cookie jar
    r = client.get("/api/auth/me")
    assert r.status_code == 200
    assert r.get_json()["user"]["email"] == "cookie3@example.com"


def test_register_rejects_breached_password(client, monkeypatch):
    monkeypatch.setattr(password_service, "is_password_breached", lambda pw: True)
    r = _register(client, password="breachedpassword123")
    assert r.status_code == 400
    assert r.get_json()["error"] == "breached_password"
    assert User.objects(email="new@example.com").count() == 0


def test_register_rejects_short_password(client):
    r = _register(client, password="short")
    assert r.status_code == 400
    assert r.get_json()["error"] == "weak_password"
    assert User.objects().count() == 0


def test_register_conflicts_with_google_only_account(client, make_user):
    make_user(email="dup@example.com")  # Google-only: no password_hash
    r = _register(client, email="dup@example.com")
    assert r.status_code == 409
    assert r.get_json()["error"] == "account_exists_use_oauth"


def test_login_returns_session_for_valid_credentials(client):
    _register(client, email="log@example.com")
    r = client.post("/api/auth/login", json={"email": "log@example.com", "password": VALID_PW})
    assert r.status_code == 200
    assert r.get_json()["token"]


def test_login_rejects_google_only_account(client, make_user):
    make_user(email="goog@example.com")
    r = client.post("/api/auth/login", json={"email": "goog@example.com", "password": "anything12345"})
    assert r.status_code == 409
    assert r.get_json()["error"] == "account_exists_use_oauth"


def test_login_locks_after_five_failures_within_window(client):
    _register(client, email="lock@example.com")
    codes = []
    for _ in range(5):
        codes.append(client.post("/api/auth/login",
                                 json={"email": "lock@example.com", "password": "wrongpassword"}).status_code)
    assert codes[-1] == 423  # 5th failure trips the lockout
    # Even the correct password is now refused until the window passes.
    r = client.post("/api/auth/login", json={"email": "lock@example.com", "password": VALID_PW})
    assert r.status_code == 423
    assert r.get_json()["error"] == "account_locked"


def test_login_unlocks_after_window_expires(client):
    _register(client, email="unlock@example.com")
    user = User.objects(email="unlock@example.com").first()
    user.failed_login_attempts = 5
    user.locked_until = utcnow() - timedelta(minutes=1)  # lock already expired
    user.save()
    r = client.post("/api/auth/login", json={"email": "unlock@example.com", "password": VALID_PW})
    assert r.status_code == 200
    assert r.get_json()["token"]


def test_reset_password_token_is_single_use_and_expires(client):
    _register(client, email="reset@example.com")
    user = User.objects(email="reset@example.com").first()

    # Single use: token works once, then is rejected.
    token = password_service.create_reset_token(user)
    r1 = client.post("/api/auth/reset-password", json={"token": token, "new_password": "brandnewpassword1"})
    assert r1.status_code == 200
    r2 = client.post("/api/auth/reset-password", json={"token": token, "new_password": "anotherpassword12"})
    assert r2.status_code == 400
    assert r2.get_json()["error"] == "invalid_or_expired_token"

    # Expiry: an expired token is rejected.
    user.reload()
    expired = password_service.create_reset_token(user)
    user.password_reset_expires_at = utcnow() - timedelta(minutes=1)
    user.save()
    r3 = client.post("/api/auth/reset-password", json={"token": expired, "new_password": "yetanotherpass12"})
    assert r3.status_code == 400


def test_forgot_password_always_ok_no_enumeration(client):
    _register(client, email="known@example.com")
    r_known = client.post("/api/auth/forgot-password", json={"email": "known@example.com"})
    r_unknown = client.post("/api/auth/forgot-password", json={"email": "nobody@example.com"})
    assert r_known.status_code == 200 and r_unknown.status_code == 200
    assert r_known.get_json()["ok"] is True and r_unknown.get_json()["ok"] is True
    # A reset token was minted only for the real account.
    assert User.objects(email="known@example.com").first().password_reset_token_hash is not None


def test_password_auth_rate_limited():
    """With rate limiting on, the 5/min auth cap returns 429."""
    import os

    from app import create_app
    from app.config import TestConfig

    class RateLimitedConfig(TestConfig):
        RATELIMIT_ENABLED = True
        AUTH_PASSWORD_RATE_LIMIT = "3 per minute"
        GOOGLE_TOKEN_ENCRYPTION_KEY = os.environ["GOOGLE_TOKEN_ENCRYPTION_KEY"]

    app = create_app(RateLimitedConfig)
    with app.app_context():
        client = app.test_client()
        codes = [
            client.post("/api/auth/login", json={"email": "rl@example.com", "password": "nope"}).status_code
            for _ in range(5)
        ]
        assert 429 in codes
        from mongoengine.connection import get_db
        test_db = get_db()
        for coll in test_db.list_collection_names():
            test_db.drop_collection(coll)
