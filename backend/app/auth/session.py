"""App session management.

The app session is a short JWT delivered as an httpOnly, SameSite cookie -- it is
NOT a Google token and is never readable by browser JavaScript. For non-browser
clients (and tests) a `Authorization: Bearer <jwt>` header is also accepted.
"""
from __future__ import annotations

from datetime import timedelta
from functools import wraps
from urllib.parse import urlparse

import jwt
from flask import current_app, g, jsonify, request

from app.models import User
from app.models.types import utcnow


def issue_session_token(user: User) -> str:
    now = utcnow()
    ttl = int(current_app.config["APP_JWT_TTL_SECONDS"])
    payload = {
        "sub": str(user.id),
        "email": user.email,
        # Session epoch: lets a user invalidate all their outstanding tokens by
        # bumping User.session_epoch (see get_current_user + erasure_service).
        "sepoch": int(user.session_epoch or 0),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl)).timestamp()),
    }
    return jwt.encode(payload, current_app.config["APP_JWT_SECRET"], algorithm="HS256")


def decode_session_token(token: str) -> dict | None:
    try:
        return jwt.decode(token, current_app.config["APP_JWT_SECRET"], algorithms=["HS256"])
    except jwt.PyJWTError:
        return None


def _read_token() -> str | None:
    token = request.cookies.get(current_app.config["SESSION_COOKIE_NAME"])
    if token:
        return token
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        return auth[7:]
    return None


def get_current_user() -> User | None:
    token = _read_token()
    if not token:
        return None
    data = decode_session_token(token)
    if not data:
        return None
    user_id = data.get("sub")
    if not user_id:
        return None
    try:
        user = User.objects(id=user_id).first()
    except Exception:
        return None
    if user is None:
        return None
    # Reject a token whose session epoch is stale (all sessions were invalidated,
    # e.g. by erasure). A legacy token without the claim defaults to 0, which
    # matches a user's default epoch, so pre-existing sessions stay valid.
    if int(data.get("sepoch", 0)) != int(user.session_epoch or 0):
        return None
    return user


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_current_user()
        if user is None:
            return jsonify({"error": "unauthorized", "message": "Sign in required."}), 401
        g.current_user = user
        return fn(*args, **kwargs)

    # Read by the OpenAPI generator to mark the operation as secured. `wraps`
    # copies __dict__, so this survives any outer decorator that also wraps.
    wrapper.__login_required__ = True
    return wrapper


def _host_only(hostport: str | None) -> str | None:
    """Bare lowercase hostname, port stripped (cookies are port-agnostic)."""
    if not hostport:
        return None
    return hostport.split(":", 1)[0].strip().lower() or None


def _shared_parent_domain(backend_host: str | None, frontend_host: str | None) -> str | None:
    """The Domain a cookie must carry to be valid on BOTH hosts: their longest
    common dot-delimited suffix.

    Returns None (host-only cookie) when there is no safe shared parent:
    - same host (a same-origin deployment needs no Domain),
    - an IP address or a dotless host such as ``localhost``,
    - two hosts that share only a single label (e.g. a public suffix like
      ``com``) -- those are genuinely different sites and must not share a cookie.

    Examples: (apis.talo.cortexcraft.com, talo.cortexcraft.com) ->
    talo.cortexcraft.com; (app.example.com, api.example.com) -> example.com;
    (localhost:8081, localhost:5000) -> None.
    """
    if not backend_host or not frontend_host or backend_host == frontend_host:
        return None
    if backend_host.replace(".", "").isdigit() or "." not in backend_host:
        return None
    common: list[str] = []
    for b_label, f_label in zip(reversed(backend_host.split(".")), reversed(frontend_host.split("."))):
        if b_label != f_label:
            break
        common.insert(0, b_label)
    # < 2 labels means the only thing in common is a TLD/public suffix -> the
    # browser would reject it (and it wouldn't be the same site anyway).
    if len(common) < 2:
        return None
    return ".".join(common)


def _resolve_cookie_domain(response) -> str | None:
    """Cookie Domain to use for this session cookie.

    An explicit ``SESSION_COOKIE_DOMAIN`` always wins (operator override for
    exotic topologies). Otherwise it is derived from the live request so the
    SAME image works unchanged across localhost, same-origin prod and a
    split-origin prod where the API (which emits this response, e.g.
    apis.talo.cortexcraft.com) and the SPA (the redirect target / calling
    origin, e.g. talo.cortexcraft.com) are different subdomains. Without a shared
    Domain the session cookie is scoped to the API host alone and the SPA's
    /api/auth/me comes back 401 -- the exact bug behind the /dashboard -> /
    bounce. Mirrors how redirect_uri/return_to are derived from the request (see
    client_redirect.py): nothing per-deployment is hardcoded.
    """
    explicit = current_app.config.get("SESSION_COOKIE_DOMAIN")
    if explicit:
        return explicit
    try:
        backend_host = _host_only(request.host)
        # OAuth sign-in redirects the browser to the frontend origin (Location);
        # password login/register/logout are same-scope XHRs carrying an Origin.
        location = response.headers.get("Location")
        frontend_host = _host_only(urlparse(location).hostname) if location else None
        if not frontend_host:
            frontend_host = _host_only(urlparse(request.headers.get("Origin", "")).hostname)
        return _shared_parent_domain(backend_host, frontend_host)
    except Exception:
        # Cookie scoping must never break sign-in; fall back to host-only.
        return None


def set_session_cookie(response, token: str):
    response.set_cookie(
        current_app.config["SESSION_COOKIE_NAME"],
        token,
        max_age=int(current_app.config["APP_JWT_TTL_SECONDS"]),
        httponly=True,
        secure=bool(current_app.config["SESSION_COOKIE_SECURE"]),
        samesite=current_app.config["SESSION_COOKIE_SAMESITE"],
        # Scope to the shared parent domain when the SPA and the API sit on
        # different subdomains (split-origin prod), else host-only. Derived from
        # the request so no domain is hardcoded -- see _resolve_cookie_domain.
        domain=_resolve_cookie_domain(response),
        path="/",
    )
    return response


def clear_session_cookie(response):
    # Must delete with the SAME domain the cookie was set with, or the browser
    # keeps the (differently-scoped) session cookie and logout doesn't stick.
    response.delete_cookie(
        current_app.config["SESSION_COOKIE_NAME"],
        domain=_resolve_cookie_domain(response),
        path="/",
    )
    return response
