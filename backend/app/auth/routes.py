"""Authentication routes: 'Continue with Google' sign-in and the shared OAuth
callback (used for both sign-in and per-service connection).
"""
from __future__ import annotations

from urllib.parse import urlencode

from flask import Blueprint, current_app, g, jsonify, redirect, request

from app.auth.client_redirect import origin_allowed, redirect_to_client
from app.auth.session import (
    clear_session_cookie,
    get_current_user,
    issue_session_token,
    login_required,
    set_session_cookie,
)
from app.extensions import limiter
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


def _origin_allowed(url: str) -> bool:
    return origin_allowed(url)


def _redirect_to_client(return_to: str, **params):
    return redirect_to_client(return_to, **params)


@auth_bp.get("/login/google")
@limiter.limit(_oauth_limit)
def login_google():
    """Start 'Continue with Google'. Returns the consent URL for the frontend."""
    missing = gauth.missing_oauth_config()
    if missing:
        return _oauth_config_error(missing)

    return_to = request.args.get("return_to")
    if return_to and not _origin_allowed(return_to):
        return jsonify({
            "error": "invalid_return_to",
            "message": "return_to origin is not allowed.",
        }), 400

    url, _ = gauth.build_authorization_url(
        flow=gauth.FLOW_SIGNIN,
        scopes=scope_registry.SIGNIN_SCOPES,
        return_to=return_to,
    )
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
        return _handle_signin(tokens, granted, state)
    return _handle_connect(state, tokens, granted)


def _upsert_user_from_google_claims(claims: dict) -> tuple[User, bool]:
    """Create or update the app user from verified Google id_token claims."""
    sub = claims["sub"]
    email = (claims.get("email") or "").strip()
    if not email:
        raise ValueError("Google account did not include an email address.")

    user = User.objects(google_subject_id=sub).first()
    created = user is None
    if user is None:
        user = User(
            google_subject_id=sub,
            email=email,
            display_name=claims.get("name"),
            avatar_url=claims.get("picture"),
        )
    else:
        user.email = email or user.email
        user.display_name = claims.get("name", user.display_name)
        user.avatar_url = claims.get("picture", user.avatar_url)
    user.last_login_at = utcnow()
    user.save()
    return user, created


@auth_bp.post("/google/mobile")
@limiter.limit(_oauth_limit)
def google_mobile_signin():
    """Exchange a native Google Sign-In id_token for an app session (Bearer JWT)."""
    missing = gauth.missing_oauth_config()
    if missing:
        return _oauth_config_error(missing)

    body = request.get_json(silent=True) or {}
    id_token = body.get("id_token")
    if not id_token or not isinstance(id_token, str):
        return jsonify({
            "error": "invalid_request",
            "message": "id_token is required.",
        }), 400

    try:
        claims = gauth.verify_id_token(id_token)
        user, created = _upsert_user_from_google_claims(claims)
    except ValueError as exc:
        return jsonify({"error": "invalid_id_token", "message": str(exc)}), 401
    except Exception:
        return jsonify({
            "error": "invalid_id_token",
            "message": "Google id_token verification failed.",
        }), 401

    token = issue_session_token(user)
    return jsonify({
        "token": token,
        "user": user.to_public_dict(),
        "created": created,
    }), 200


def _handle_signin(tokens: dict, granted: list[str], state: dict | None = None):
    state = state or {}
    return_to = state.get("return_to")
    client_return = return_to if return_to and _origin_allowed(return_to) else None

    id_token = tokens.get("id_token")
    if not id_token:
        if client_return:
            return _redirect_to_client(client_return, auth_error="no_id_token")
        return _frontend_redirect("/", auth_error="no_id_token")
    try:
        claims = gauth.verify_id_token(id_token)
        user, _created = _upsert_user_from_google_claims(claims)
    except Exception:
        if client_return:
            return _redirect_to_client(client_return, auth_error="invalid_id_token")
        return _frontend_redirect("/", auth_error="invalid_id_token")

    token = issue_session_token(user)
    if client_return:
        return _redirect_to_client(client_return, token=token)

    resp = _frontend_redirect("/dashboard", signed_in="1")
    return set_session_cookie(resp, token)


def _handle_connect(state: dict, tokens: dict, granted: list[str]):
    return_to = state.get("return_to")
    client_return = return_to if return_to and origin_allowed(return_to) else None

    user = get_current_user()
    state_user_id = state.get("user_id")

    if client_return:
        if not state_user_id:
            return redirect_to_client(client_return, connect_error="session_mismatch")
        user = User.objects(id=state_user_id).first()
        if user is None:
            return redirect_to_client(client_return, connect_error="session_mismatch")
    elif user is None or str(user.id) != str(state_user_id):
        return _frontend_redirect("/dashboard", connect_error="session_mismatch")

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

    service = state.get("service") or "google"
    if client_return:
        return redirect_to_client(
            client_return,
            connected=service,
            token=issue_session_token(user),
        )
    return _frontend_redirect("/dashboard", connected=service)
