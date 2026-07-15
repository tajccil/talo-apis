"""App session management.

The app session is a short JWT delivered as an httpOnly, SameSite cookie -- it is
NOT a Google token and is never readable by browser JavaScript. For non-browser
clients (and tests) a `Authorization: Bearer <jwt>` header is also accepted.
"""
from __future__ import annotations

from datetime import timedelta
from functools import wraps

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
        return User.objects(id=user_id).first()
    except Exception:
        return None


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


def set_session_cookie(response, token: str):
    response.set_cookie(
        current_app.config["SESSION_COOKIE_NAME"],
        token,
        max_age=int(current_app.config["APP_JWT_TTL_SECONDS"]),
        httponly=True,
        secure=bool(current_app.config["SESSION_COOKIE_SECURE"]),
        samesite=current_app.config["SESSION_COOKIE_SAMESITE"],
        # Scope the cookie to the shared parent domain when the SPA and the API
        # sit on different subdomains (split-origin prod), else host-only. See
        # Config.SESSION_COOKIE_DOMAIN.
        domain=current_app.config.get("SESSION_COOKIE_DOMAIN"),
        path="/",
    )
    return response


def clear_session_cookie(response):
    # Must delete with the SAME domain the cookie was set with, or the browser
    # keeps the (differently-scoped) session cookie and logout doesn't stick.
    response.delete_cookie(
        current_app.config["SESSION_COOKIE_NAME"],
        domain=current_app.config.get("SESSION_COOKIE_DOMAIN"),
        path="/",
    )
    return response
