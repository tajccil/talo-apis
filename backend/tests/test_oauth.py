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


def test_callback_error_before_state_lands_on_the_right_host_not_a_stale_frontend_url(client, app):
    """Root-cause regression: an error that happens BEFORE OAuth state is even
    decoded (e.g. invalid_state) has no return_to to fall back on. Previously
    that always collapsed to the static FRONTEND_URL default -- which is
    exactly how a production callback could still land on a stale localhost.
    FRONTEND_URL_BY_HOST maps this request's own Host to its real frontend, so
    it must be used instead of FRONTEND_URL."""
    app.config["FRONTEND_URL"] = "http://localhost:8081"
    app.config["FRONTEND_URL_BY_HOST"] = {"apis.talo.cortexcraft.com": "https://talo.cortexcraft.com"}

    r = client.get(
        "/api/google/oauth/callback?code=abc&state=not-a-valid-state",
        base_url="https://apis.talo.cortexcraft.com",
    )
    assert r.status_code == 302
    assert r.headers["Location"] == "https://talo.cortexcraft.com/?auth_error=invalid_state"


def test_callback_error_falls_back_to_frontend_url_when_host_unmapped(client, app):
    app.config["FRONTEND_URL"] = "http://localhost:8081"
    app.config["FRONTEND_URL_BY_HOST"] = {"apis.talo.cortexcraft.com": "https://talo.cortexcraft.com"}

    r = client.get("/api/google/oauth/callback?code=abc&state=not-a-valid-state")
    assert r.status_code == 302
    assert r.headers["Location"].startswith("http://localhost:8081/")


def test_signin_with_no_return_to_still_lands_on_the_requests_own_frontend(client, app, monkeypatch):
    """A client that never sends return_to (stale build) and sends no
    Origin/Referer either must still redirect to the frontend that matches the
    Host it was reached on -- not a hardcoded default. This is the exact bug
    reported: Google/Microsoft sign-in succeeding but landing on localhost when
    accessed through a real production domain."""
    app.config["FRONTEND_URL"] = "http://localhost:8081"
    app.config["FRONTEND_URL_BY_HOST"] = {"apis.talo.cortexcraft.com": "https://talo.cortexcraft.com"}
    app.config["ALLOWED_ORIGINS"] = ["https://talo.cortexcraft.com", "http://localhost:8081"]

    state = gauth.create_state({"flow": "signin", "cv": "verifier"})  # no return_to
    monkeypatch.setattr(gauth, "exchange_code", lambda code, cv, redirect_uri=None: {
        "access_token": "at", "id_token": "idtok", "refresh_token": "rt",
        "expires_in": 3600, "scope": "openid email profile",
    })
    monkeypatch.setattr(gauth, "verify_id_token", lambda t: {
        "sub": "google-prod-sub", "email": "prod@example.com", "name": "Prod User",
        "picture": "http://img/x.png", "iss": "https://accounts.google.com",
    })

    r = client.get(
        f"/api/google/oauth/callback?code=abc&state={state}",
        base_url="https://apis.talo.cortexcraft.com",
    )
    assert r.status_code == 302
    assert r.headers["Location"] == "https://talo.cortexcraft.com/dashboard?signed_in=1"


def _session_cookie_header(response):
    for header in response.headers.getlist("Set-Cookie"):
        if header.startswith("gah_session="):
            return header
    return None


def _configure_split_origin(app):
    """Prod topology: SPA on talo.cortexcraft.com, API/OAuth callback on the
    apis. subdomain. SESSION_COOKIE_DOMAIN is deliberately left UNSET so these
    tests exercise the real deployed default: the cookie domain is derived
    automatically from the request (see session._resolve_cookie_domain)."""
    app.config["ALLOWED_ORIGINS"] = ["https://talo.cortexcraft.com", "https://apis.talo.cortexcraft.com"]
    app.config["FRONTEND_URL_BY_HOST"] = {"apis.talo.cortexcraft.com": "https://talo.cortexcraft.com"}
    app.config["SESSION_COOKIE_DOMAIN"] = None


def _stub_google(monkeypatch, sub, email):
    monkeypatch.setattr(gauth, "exchange_code", lambda code, cv, redirect_uri=None: {
        "access_token": "at", "id_token": "idtok", "refresh_token": "rt",
        "expires_in": 3600, "scope": "openid email profile",
    })
    monkeypatch.setattr(gauth, "verify_id_token", lambda t: {
        "sub": sub, "email": email, "name": "U",
        "picture": "http://img/x.png", "iss": "https://accounts.google.com",
    })


def test_split_origin_auto_scopes_cookie_to_shared_parent_domain(client, app, monkeypatch):
    """Split-origin prod regression: the SPA (talo.cortexcraft.com) and the API/
    OAuth callback (apis.talo.cortexcraft.com) live on different subdomains. With
    NO cookie-domain config, the callback must AUTO-derive Domain=<shared parent>
    so the SPA can present the cookie to /api/auth/me — otherwise the cookie is
    host-only on the API subdomain, /me returns 401, and the app bounces
    /dashboard -> /."""
    _configure_split_origin(app)
    _stub_google(monkeypatch, "google-split-sub", "split@example.com")
    state = gauth.create_state({"flow": "signin", "cv": "verifier", "return_to": "https://talo.cortexcraft.com"})

    r = client.get(
        f"/api/google/oauth/callback?code=abc&state={state}",
        base_url="https://apis.talo.cortexcraft.com",
    )
    assert r.status_code == 302
    assert r.headers["Location"] == "https://talo.cortexcraft.com/dashboard?signed_in=1"
    cookie = _session_cookie_header(r)
    assert cookie and "Domain=talo.cortexcraft.com" in cookie, cookie


def test_split_origin_full_roundtrip_me_returns_200_on_spa_origin(client, app, monkeypatch):
    """End-to-end objective (Google): OAuth success -> cookie stored -> the SPA's
    very next GET /api/auth/me (on its OWN origin, a different subdomain than the
    callback) returns 200. The shared test client keeps a real cookie jar and
    domain-matches like Chrome, so this reproduces the deployed flow with the
    auto-derived shared-parent Domain."""
    _configure_split_origin(app)
    _stub_google(monkeypatch, "google-rt-sub", "rt@example.com")
    state = gauth.create_state({"flow": "signin", "cv": "verifier", "return_to": "https://talo.cortexcraft.com"})

    cb = client.get(
        f"/api/google/oauth/callback?code=abc&state={state}",
        base_url="https://apis.talo.cortexcraft.com",
    )
    assert cb.status_code == 302
    me = client.get("/api/auth/me", base_url="https://talo.cortexcraft.com")
    assert me.status_code == 200
    assert me.get_json()["user"]["email"] == "rt@example.com"


def test_cross_registrable_domain_stays_host_only(client, app, monkeypatch):
    """Guard against over-scoping: when the callback host and the frontend share
    no registrable parent (only a public suffix like 'com'), the cookie must stay
    host-only — a shared Domain there would be rejected by the browser and is not
    the same site anyway. This keeps the cross-site (SameSite=None) topology,
    Recipe B in .env.example, working unchanged."""
    app.config["ALLOWED_ORIGINS"] = ["https://frontend.example.net", "https://api.example.com"]
    app.config["SESSION_COOKIE_DOMAIN"] = None
    _stub_google(monkeypatch, "google-xsite-sub", "xsite@example.com")
    state = gauth.create_state({"flow": "signin", "cv": "verifier", "return_to": "https://frontend.example.net"})

    r = client.get(
        f"/api/google/oauth/callback?code=abc&state={state}",
        base_url="https://api.example.com",
    )
    assert r.status_code == 302
    cookie = _session_cookie_header(r)
    assert cookie and "Domain=" not in cookie, cookie


def test_explicit_cookie_domain_override_is_respected(client, app, monkeypatch):
    """An operator override always wins over auto-derivation (exotic TLDs etc.)."""
    _configure_split_origin(app)
    app.config["SESSION_COOKIE_DOMAIN"] = "cortexcraft.com"
    _stub_google(monkeypatch, "google-override-sub", "override@example.com")
    state = gauth.create_state({"flow": "signin", "cv": "verifier", "return_to": "https://talo.cortexcraft.com"})

    r = client.get(
        f"/api/google/oauth/callback?code=abc&state={state}",
        base_url="https://apis.talo.cortexcraft.com",
    )
    cookie = _session_cookie_header(r)
    # Override wins over the auto-derived talo.cortexcraft.com.
    assert cookie and "Domain=cortexcraft.com" in cookie, cookie


def test_same_origin_signin_leaves_cookie_host_only(client, app, monkeypatch):
    """Same-origin deployment (callback and SPA on the same host): the cookie
    stays host-only — no Domain attribute — which is the correct default."""
    app.config["SESSION_COOKIE_DOMAIN"] = None
    _stub_google(monkeypatch, "google-hostonly-sub", "hostonly@example.com")
    state = gauth.create_state({"flow": "signin", "cv": "verifier"})

    r = client.get(f"/api/google/oauth/callback?code=abc&state={state}")
    assert r.status_code == 302
    cookie = _session_cookie_header(r)
    assert cookie and "Domain=" not in cookie, cookie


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


def _authz_redirect_uri(authorization_url: str) -> str:
    """The redirect_uri the backend told the provider to use."""
    return dict(parse_qsl(urlparse(authorization_url).query))["redirect_uri"]


def test_login_google_redirect_uri_follows_the_request_origin(client, app):
    """The core fix: the redirect_uri handed to Google is the callback on the
    origin the browser actually reached us through (allow-listed), NOT the
    localhost baked into GOOGLE_OAUTH_REDIRECT_URI. This is what stops the
    provider bouncing back to localhost on a real deployment."""
    app.config["ALLOWED_ORIGINS"] = ["https://apis.talo.cortexcraft.com"]
    app.config["GOOGLE_OAUTH_REDIRECT_URI"] = "http://localhost:8081/api/google/oauth/callback"

    r = client.get("/api/auth/login/google", base_url="https://apis.talo.cortexcraft.com")

    authorization_url = r.get_json()["authorization_url"]
    assert _authz_redirect_uri(authorization_url) == (
        "https://apis.talo.cortexcraft.com/api/google/oauth/callback"
    )


def test_login_google_redirect_uri_falls_back_when_origin_not_allowlisted(client, app):
    """A request from an origin we don't recognise (or a forged Host header)
    must NOT become the redirect_uri -- that would hand the auth code to an
    attacker. We fall back to the configured value instead."""
    app.config["ALLOWED_ORIGINS"] = ["https://talo.cortexcraft.com"]
    app.config["GOOGLE_OAUTH_REDIRECT_URI"] = "http://localhost:5000/api/google/oauth/callback"

    r = client.get("/api/auth/login/google", base_url="https://attacker.example")

    authorization_url = r.get_json()["authorization_url"]
    assert _authz_redirect_uri(authorization_url) == (
        "http://localhost:5000/api/google/oauth/callback"
    )


def test_signin_microsoft_redirect_uri_follows_the_request_origin(client, app):
    app.config["MICROSOFT_OAUTH_CLIENT_ID"] = "ms-id"
    app.config["MICROSOFT_OAUTH_CLIENT_SECRET"] = "ms-secret"
    app.config["ALLOWED_ORIGINS"] = ["https://apis.talo.cortexcraft.com"]
    app.config["MICROSOFT_OAUTH_REDIRECT_URI"] = "http://localhost:8081/api/microsoft/oauth/callback"

    r = client.get("/api/auth/signin/microsoft", base_url="https://apis.talo.cortexcraft.com")

    authorization_url = r.get_json()["authorization_url"]
    assert _authz_redirect_uri(authorization_url) == (
        "https://apis.talo.cortexcraft.com/api/microsoft/oauth/callback"
    )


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


def test_web_signin_returns_to_its_own_origin_with_a_cookie(client, app, monkeypatch):
    """A web frontend that started the flow from its own origin is sent back to
    <that origin>/dashboard?signed_in=1 with the session cookie -- NOT to the
    deployment's default FRONTEND_URL and NOT with a token in the URL (that's
    reserved for native deep-link clients)."""
    app.config["ALLOWED_ORIGINS"] = ["http://127.0.0.1:8081", "https://talo.example.com"]
    app.config["FRONTEND_URL"] = "http://127.0.0.1:8081"
    return_to = "https://talo.example.com"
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
    # Back to the frontend the user actually started from, not FRONTEND_URL.
    assert location == "https://talo.example.com/dashboard?signed_in=1"
    assert "token=" not in location
    assert _session_cookie_value(r), "web sign-in must set the session cookie"
    assert User.objects(google_subject_id="google-web-sub").first() is not None


def test_web_signin_deep_link_client_gets_token_in_url(client, app, monkeypatch):
    """A native app (talofrontend://) can't hold a cookie, so it still receives
    the session token in the return URL."""
    return_to = "talofrontend://auth/callback"
    state = gauth.create_state({"flow": "signin", "cv": "verifier", "return_to": return_to})
    monkeypatch.setattr(gauth, "exchange_code", lambda code, cv, redirect_uri=None: {
        "access_token": "at", "id_token": "idtok", "refresh_token": "rt",
        "expires_in": 3600, "scope": "openid email profile",
    })
    monkeypatch.setattr(gauth, "verify_id_token", lambda t: {
        "sub": "google-mobile-web-sub", "email": "m@example.com", "name": "M",
        "picture": "http://img/x.png", "iss": "https://accounts.google.com",
    })

    r = client.get(f"/api/google/oauth/callback?code=abc&state={state}")
    assert r.status_code == 302
    location = r.headers["Location"]
    assert location.startswith("talofrontend://auth/callback")
    assert "token=" in location

    token = location.split("token=", 1)[1].split("&", 1)[0]
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.get_json()["user"]["email"] == "m@example.com"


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


def test_connect_with_deep_link_return_to_redirects_mobile_client(client, app, make_user, monkeypatch):
    """A native app connecting a service (no cookie) is bounced back to its
    deep link with the connected service and a fresh session token."""
    user = make_user()
    return_to = "talofrontend://auth/callback"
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


def test_connect_with_web_return_to_redirects_to_that_origin_dashboard(client, app, make_user, auth_headers, monkeypatch):
    """A web frontend connecting a service is returned to its OWN origin's
    dashboard (cookie session), not the deployment default FRONTEND_URL."""
    app.config["ALLOWED_ORIGINS"] = ["http://127.0.0.1:8081", "https://talo.example.com"]
    app.config["FRONTEND_URL"] = "http://127.0.0.1:8081"
    user = make_user()
    scopes = scope_registry.scopes_for("calendar")
    state = gauth.create_state({
        "flow": "connect",
        "user_id": str(user.id),
        "service": "calendar",
        "cv": "v",
        "return_to": "https://talo.example.com",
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
    assert r.headers["Location"] == "https://talo.example.com/dashboard?connected=calendar"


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


def test_connect_rejects_google_account_mismatch_on_sub(
    client, app, make_user, monkeypatch
):
    user = make_user(email="taj@example.com", sub="sub-talo")
    scopes = scope_registry.scopes_for("calendar")
    state = gauth.create_state({
        "flow": "connect",
        "user_id": str(user.id),
        "service": "calendar",
        "cv": "v",
        "return_to": "talofrontend://auth/callback",
    })
    monkeypatch.setattr(gauth, "exchange_code", lambda code, cv, redirect_uri=None: {
        "access_token": "at",
        "refresh_token": "rt",
        "expires_in": 3600,
        "scope": " ".join(scopes),
        "id_token": "idtok",
    })
    monkeypatch.setattr(gauth, "verify_id_token", lambda t: {
        "sub": "sub-other-gmail",
        "email": "other@gmail.com",
        "iss": "https://accounts.google.com",
    })

    r = client.get(f"/api/google/oauth/callback?code=abc&state={state}")
    assert r.status_code == 302
    assert "connect_error=google_account_mismatch" in r.headers["Location"]
    assert ConnectedAccount.objects(user_id=str(user.id)).first() is None


def test_connect_rejects_google_account_mismatch_on_email(
    client, app, make_user, monkeypatch
):
    user = make_user(email="taj@cortexcraft.com", sub="sub-talo")
    scopes = scope_registry.scopes_for("calendar")
    state = gauth.create_state({
        "flow": "connect",
        "user_id": str(user.id),
        "service": "calendar",
        "cv": "v",
        "return_to": "talofrontend://auth/callback",
    })
    monkeypatch.setattr(gauth, "exchange_code", lambda code, cv, redirect_uri=None: {
        "access_token": "at",
        "refresh_token": "rt",
        "expires_in": 3600,
        "scope": " ".join(scopes),
        "id_token": "idtok",
    })
    # Same sub but wrong email / hd (defensive).
    monkeypatch.setattr(gauth, "verify_id_token", lambda t: {
        "sub": "sub-talo",
        "email": "shaik@gmail.com",
        "hd": "gmail.com",
        "iss": "https://accounts.google.com",
    })

    r = client.get(f"/api/google/oauth/callback?code=abc&state={state}")
    assert "connect_error=google_account_mismatch" in r.headers["Location"]
    assert ConnectedAccount.objects(user_id=str(user.id)).first() is None


def test_native_connect_exchanges_server_auth_code(
    client, app, make_user, auth_headers, monkeypatch
):
    user = make_user(email="taj@cortexcraft.com", sub="sub-talo")
    scopes = scope_registry.scopes_for("calendar")

    monkeypatch.setattr(gauth, "exchange_server_auth_code", lambda code: {
        "access_token": "at",
        "refresh_token": "rt-native",
        "expires_in": 3600,
        "scope": " ".join(scopes),
        "id_token": "idtok",
    })
    monkeypatch.setattr(gauth, "verify_id_token", lambda t: {
        "sub": "sub-talo",
        "email": "taj@cortexcraft.com",
        "hd": "cortexcraft.com",
        "iss": "https://accounts.google.com",
    })

    r = client.post(
        "/api/connections/calendar/connect/native",
        headers=auth_headers(user),
        json={"server_auth_code": "server-code", "id_token": "idtok"},
    )
    assert r.status_code == 200
    body = r.get_json()
    assert body["connected"] is True
    assert body["service"] == "calendar"
    account = ConnectedAccount.objects(user_id=str(user.id)).first()
    assert account is not None
    assert set(scopes).issubset(set(account.granted_scopes))


def test_native_connect_rejects_account_mismatch(
    client, app, make_user, auth_headers, monkeypatch
):
    user = make_user(email="taj@cortexcraft.com", sub="sub-talo")
    monkeypatch.setattr(gauth, "verify_id_token", lambda t: {
        "sub": "sub-gmail",
        "email": "other@gmail.com",
        "iss": "https://accounts.google.com",
    })

    r = client.post(
        "/api/connections/calendar/connect/native",
        headers=auth_headers(user),
        json={"server_auth_code": "server-code", "id_token": "idtok"},
    )
    assert r.status_code == 409
    assert r.get_json()["error"] == "google_account_mismatch"
    assert ConnectedAccount.objects(user_id=str(user.id)).first() is None


def test_save_connection_new_refresh_token_replaces_scopes_not_merge(
    app, make_user, connect_account
):
    """New RT must not keep phantom scopes from a prior narrower grant merge."""
    from app.integrations.core import token_manager

    user = make_user()
    gmail = "https://www.googleapis.com/auth/gmail.readonly"
    calendar = "https://www.googleapis.com/auth/calendar.events"
    connect_account(user, [gmail, calendar])

    token_manager.save_connection(
        user=user,
        provider_account_id=user.google_subject_id,
        refresh_token="rt-new-narrow",
        scopes=[calendar],
        access_token="at",
        expires_in=3600,
    )
    account = ConnectedAccount.objects(user_id=str(user.id)).first()
    assert account.granted_scopes == [calendar]
    assert gmail not in account.granted_scopes


def test_native_connect_second_service_keeps_only_token_scopes(
    client, app, make_user, auth_headers, monkeypatch, connect_account
):
    """Gmail Link after Calendar must persist the token's full scope list."""
    user = make_user(email="taj@cortexcraft.com", sub="sub-talo")
    cal = "https://www.googleapis.com/auth/calendar.events"
    gmail = "https://www.googleapis.com/auth/gmail.readonly"
    connect_account(user, [cal])

    monkeypatch.setattr(gauth, "exchange_server_auth_code", lambda code: {
        "access_token": "at",
        "refresh_token": "rt-gmail",
        "expires_in": 3600,
        "scope": f"{cal} {gmail} openid email",
        "id_token": "idtok",
    })
    monkeypatch.setattr(gauth, "verify_id_token", lambda t: {
        "sub": "sub-talo",
        "email": "taj@cortexcraft.com",
        "hd": "cortexcraft.com",
        "iss": "https://accounts.google.com",
    })

    r = client.post(
        "/api/connections/gmail/connect/native",
        headers=auth_headers(user),
        json={"server_auth_code": "server-code", "id_token": "idtok"},
    )
    assert r.status_code == 200
    account = ConnectedAccount.objects(user_id=str(user.id)).first()
    assert cal in account.granted_scopes
    assert gmail in account.granted_scopes


def test_native_connect_does_not_invent_scopes_when_token_lacks_them(
    client, app, make_user, auth_headers, monkeypatch
):
    """Regression: false 'connected but haven't granted' after Gmail Link.

    Inventing registry scopes into granted_scopes made has_service(gmail) true
    while the access token only had openid/email — chat then hit Google 403.
    """
    user = make_user(email="taj@cortexcraft.com", sub="sub-talo")
    monkeypatch.setattr(gauth, "exchange_server_auth_code", lambda code: {
        "access_token": "at",
        "refresh_token": "rt-native",
        "expires_in": 3600,
        "scope": "openid email profile",
        "id_token": "idtok",
    })
    monkeypatch.setattr(gauth, "verify_id_token", lambda t: {
        "sub": "sub-talo",
        "email": "taj@cortexcraft.com",
        "hd": "cortexcraft.com",
        "iss": "https://accounts.google.com",
    })

    r = client.post(
        "/api/connections/gmail/connect/native",
        headers=auth_headers(user),
        json={"server_auth_code": "server-code", "id_token": "idtok"},
    )
    assert r.status_code == 409
    assert r.get_json()["error"] == "missing_scope"
    assert ConnectedAccount.objects(user_id=str(user.id)).first() is None


def test_gmail_connected_with_scopes_allows_service_and_triage_preflight(
    app, make_user, connect_account
):
    """connected + gmail.readonly ⇒ has_service and require_connected succeed."""
    from app.integrations.core import permission_policy as pp

    user = make_user()
    gmail_scope = "https://www.googleapis.com/auth/gmail.readonly"
    connect_account(user, [gmail_scope])

    assert pp.has_service(user, "gmail") is True
    account = pp.require_connected_service(user, "gmail")
    assert account is not None
    # Short-form scope strings must not false-negative.
    account.granted_scopes = ["gmail.readonly"]
    account.save()
    assert pp.has_service(user, "gmail") is True
    pp.require_connected_service(user, "gmail")
