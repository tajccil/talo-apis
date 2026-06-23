"""Authentication routes: 'Continue with Google' sign-in and the shared OAuth
callback (used for both sign-in and per-service connection).
"""
from __future__ import annotations

from urllib.parse import urlencode

from flask import Blueprint, current_app, g, jsonify, redirect, request

from app.auth.session import (
    clear_session_cookie,
    get_current_user,
    issue_session_token,
    login_required,
    set_session_cookie,
)
from app.extensions import db, limiter
from app.integrations.core import scope_registry, token_manager
from app.integrations.google import auth as gauth
from app.models import User
from app.models.types import utcnow

auth_bp = Blueprint("auth", __name__, url_prefix="/api/auth")
google_oauth_bp = Blueprint("google_oauth", __name__, url_prefix="/api/google")


def _oauth_limit():
    return current_app.config["OAUTH_RATE_LIMIT"]


def _oauth_config_error(missing: list[str]):
    return jsonify({
        "error": "oauth_not_configured",
        "message": "Google OAuth is not configured on the backend.",
        "missing_config": missing,
    }), 503


@auth_bp.get("/login/google")
@limiter.limit(_oauth_limit)
def login_google():
    """Start 'Continue with Google'. Returns the consent URL for the frontend."""
    missing = gauth.missing_oauth_config()
    if missing:
        return _oauth_config_error(missing)
    url, _ = gauth.build_authorization_url(flow=gauth.FLOW_SIGNIN, scopes=scope_registry.SIGNIN_SCOPES)
    return jsonify({"authorization_url": url})


@auth_bp.post("/logout")
def logout():
    resp = jsonify({"ok": True})
    return clear_session_cookie(resp), 200


@auth_bp.get("/me")
@login_required
def me():
    return jsonify({"user": g.current_user.to_public_dict()})


def _frontend_redirect(path: str, **params):
    base = current_app.config["FRONTEND_URL"].rstrip("/")
    query = f"?{urlencode(params)}" if params else ""
    return redirect(f"{base}{path}{query}")


@google_oauth_bp.get("/oauth/callback")
@limiter.limit(_oauth_limit)
def oauth_callback():
    """Single redirect URI for sign-in and incremental service connection."""
    if request.args.get("error"):
        return _frontend_redirect("/", auth_error=request.args.get("error"))

    code = request.args.get("code")
    state_raw = request.args.get("state")
    if not code or not state_raw:
        return _frontend_redirect("/", auth_error="missing_code_or_state")

    try:
        state = gauth.read_state(state_raw)  # raises on forged/expired state (CSRF)
    except Exception:
        return _frontend_redirect("/", auth_error="invalid_state")

    try:
        tokens = gauth.exchange_code(code, state["cv"])
    except Exception:
        return _frontend_redirect("/", auth_error="token_exchange_failed")

    granted = gauth.granted_scope_list(tokens)

    if state.get("flow") == gauth.FLOW_SIGNIN:
        return _handle_signin(tokens, granted)
    return _handle_connect(state, tokens, granted)


def _handle_signin(tokens: dict, granted: list[str]):
    id_token = tokens.get("id_token")
    if not id_token:
        return _frontend_redirect("/", auth_error="no_id_token")
    try:
        claims = gauth.verify_id_token(id_token)
    except Exception:
        return _frontend_redirect("/", auth_error="invalid_id_token")

    sub = claims["sub"]
    user = User.query.filter_by(google_subject_id=sub).first()
    if user is None:
        user = User(
            google_subject_id=sub,
            email=claims.get("email", ""),
            display_name=claims.get("name"),
            avatar_url=claims.get("picture"),
        )
        db.session.add(user)
    else:
        user.email = claims.get("email", user.email)
        user.display_name = claims.get("name", user.display_name)
        user.avatar_url = claims.get("picture", user.avatar_url)
    user.last_login_at = utcnow()
    db.session.commit()

    resp = _frontend_redirect("/dashboard", signed_in="1")
    return set_session_cookie(resp, issue_session_token(user))


def _handle_connect(state: dict, tokens: dict, granted: list[str]):
    # Connection requires an authenticated session that matches the state user.
    user = get_current_user()
    if user is None or str(user.id) != str(state.get("user_id")):
        return _frontend_redirect("/dashboard", connect_error="session_mismatch")

    # We need the Google account id (sub) to key the connection.
    sub = None
    if tokens.get("id_token"):
        try:
            sub = gauth.verify_id_token(tokens["id_token"]).get("sub")
        except Exception:
            sub = None
    sub = sub or user.google_subject_id

    token_manager.save_connection(
        user=user,
        provider_account_id=sub,
        refresh_token=tokens.get("refresh_token"),
        scopes=granted,
        access_token=tokens.get("access_token"),
        expires_in=tokens.get("expires_in"),
    )
    return _frontend_redirect("/dashboard", connected=state.get("service") or "google")
