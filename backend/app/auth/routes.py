"""Authentication routes: 'Continue with Google' sign-in and the shared OAuth
callback (used for both sign-in and per-service connection).
"""
from __future__ import annotations

import logging
from urllib.parse import urlencode, urlparse

from flask import Blueprint, current_app, g, jsonify, redirect, request

from app.auth import apple_auth, password_service
from app.auth.client_redirect import (
    backend_redirect_uri,
    get_frontend_base_url,
    is_mobile_return,
    origin_allowed,
    redirect_to_client,
    resolve_return_to,
)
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
from app.integrations.microsoft import auth as msauth
from app.models import User
from app.models.types import utcnow

log = logging.getLogger(__name__)

auth_bp = Blueprint("auth", __name__, url_prefix="/api/auth")
google_oauth_bp = Blueprint("google_oauth", __name__, url_prefix="/api/google")
microsoft_oauth_bp = Blueprint("microsoft_oauth", __name__, url_prefix="/api/microsoft")


def _oauth_limit():
    return current_app.config["OAUTH_RATE_LIMIT"]


def _password_limit():
    return current_app.config["AUTH_PASSWORD_RATE_LIMIT"]


def _normalize_email(raw) -> str:
    return (raw or "").strip().lower() if isinstance(raw, str) else ""


def _looks_like_email(email: str) -> bool:
    return "@" in email and "." in email.split("@")[-1] and len(email) <= 320


# --- Email / password auth (US-E1-API-1) ---------------------------------
@auth_bp.post("/register")
@limiter.limit(_password_limit)
def register():
    """Create an email/password account and issue a session (Argon2id hash)."""
    body = request.get_json(silent=True) or {}
    email = _normalize_email(body.get("email"))
    password = body.get("password")

    if not email or not _looks_like_email(email) or not isinstance(password, str):
        return jsonify({"error": "invalid_request",
                        "message": "A valid email and password are required."}), 400
    if password_service.password_too_short(password):
        return jsonify({
            "error": "weak_password",
            "message": f"Password must be at least {password_service.MIN_PASSWORD_LENGTH} characters.",
        }), 400
    if password_service.is_password_breached(password):
        return jsonify({
            "error": "breached_password",
            "message": "This password has appeared in a data breach. Please choose another.",
        }), 400

    existing = User.objects(email=email).first()
    if existing is not None:
        if existing.has_password:
            return jsonify({"error": "email_taken",
                            "message": "An account with this email already exists."}), 409
        # Google/Apple-only account: don't silently attach a password.
        return jsonify({
            "error": "account_exists_use_oauth",
            "message": "An account with this email already exists. Please sign in with Google.",
        }), 409

    user = User(
        email=email,
        password_hash=password_service.hash_password(password),
        display_name=(body.get("display_name") or email.split("@")[0]),
        last_login_at=utcnow(),
    )
    user.save()
    token = issue_session_token(user)
    # Return the token for API/mobile clients AND set the httpOnly cookie the
    # browser SPA authenticates with -- both share the same session JWT.
    resp = jsonify({"token": token, "user": user.to_public_dict(), "created": True})
    return set_session_cookie(resp, token), 201


@auth_bp.post("/login")
@limiter.limit(_password_limit)
def login():
    """Verify email/password and issue a session; lock after repeated failures."""
    body = request.get_json(silent=True) or {}
    email = _normalize_email(body.get("email"))
    password = body.get("password")
    invalid = (jsonify({"error": "invalid_credentials",
                        "message": "Incorrect email or password."}), 401)

    if not email or not isinstance(password, str) or not password:
        return jsonify({"error": "invalid_request",
                        "message": "Email and password are required."}), 400

    user = User.objects(email=email).first()
    if user is None:
        return invalid  # no user enumeration — same generic error

    if password_service.is_locked(user):
        return jsonify({
            "error": "account_locked",
            "message": "Too many failed attempts. Try again in about 15 minutes.",
        }), 423

    if not user.has_password:
        return jsonify({
            "error": "account_exists_use_oauth",
            "message": "This account was created with Google. Please sign in with Google.",
        }), 409

    if not password_service.verify_password(user.password_hash, password):
        password_service.register_failed_login(user)
        if password_service.is_locked(user):
            return jsonify({
                "error": "account_locked",
                "message": "Too many failed attempts. Try again in about 15 minutes.",
            }), 423
        return invalid

    password_service.reset_lockout(user)
    user.last_login_at = utcnow()
    user.save()
    token = issue_session_token(user)
    resp = jsonify({"token": token, "user": user.to_public_dict(), "created": False})
    return set_session_cookie(resp, token), 200


@auth_bp.post("/forgot-password")
@limiter.limit(_password_limit)
def forgot_password():
    """Trigger a reset email. Always 200 (never reveals whether the email exists)."""
    body = request.get_json(silent=True) or {}
    email = _normalize_email(body.get("email"))
    ok = jsonify({"ok": True,
                  "message": "If an account exists for that email, a reset link has been sent."})

    user = User.objects(email=email).first() if email else None
    if user is not None and user.has_password:
        raw_token = password_service.create_reset_token(user)
        base = current_app.config["FRONTEND_URL"].rstrip("/")
        password_service.send_password_reset_email(user, f"{base}/reset-password?token={raw_token}")
    return ok, 200


@auth_bp.post("/reset-password")
@limiter.limit(_password_limit)
def reset_password():
    """Consume a single-use reset token and set a new Argon2id password hash."""
    body = request.get_json(silent=True) or {}
    token = body.get("token")
    new_password = body.get("new_password")

    if not isinstance(token, str) or not token or not isinstance(new_password, str):
        return jsonify({"error": "invalid_request",
                        "message": "token and new_password are required."}), 400
    if password_service.password_too_short(new_password):
        return jsonify({
            "error": "weak_password",
            "message": f"Password must be at least {password_service.MIN_PASSWORD_LENGTH} characters.",
        }), 400
    if password_service.is_password_breached(new_password):
        return jsonify({"error": "breached_password",
                        "message": "This password has appeared in a data breach. Please choose another."}), 400

    user = password_service.consume_reset_token(token)
    if user is None:
        return jsonify({"error": "invalid_or_expired_token",
                        "message": "This reset link is invalid or has expired."}), 400

    user.password_hash = password_service.hash_password(new_password)
    password_service.reset_lockout(user)  # a reset also clears any lockout
    return jsonify({"ok": True, "message": "Your password has been updated."}), 200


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


def _google_redirect_uri() -> str:
    """The Google callback on the origin this request arrived through (see
    client_redirect.backend_redirect_uri), so the provider never bounces the
    browser to a stale localhost from a misconfigured env var."""
    return backend_redirect_uri(
        "/api/google/oauth/callback", current_app.config["GOOGLE_OAUTH_REDIRECT_URI"]
    )


def _microsoft_redirect_uri() -> str:
    return backend_redirect_uri(
        "/api/microsoft/oauth/callback", current_app.config["MICROSOFT_OAUTH_REDIRECT_URI"]
    )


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
        return_to=resolve_return_to(return_to),
        redirect_uri=_google_redirect_uri(),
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


def _frontend_redirect(path: str, base: str | None = None, **params):
    """Redirect the browser to a frontend page. ``base`` is the origin the flow
    started from (a validated ``return_to``); when absent we fall back to
    get_frontend_base_url(), which maps THIS request's own Host to its
    deployment's frontend (config-driven -- see client_redirect.py) rather than
    collapsing straight to a single static FRONTEND_URL. This is what makes the
    post-login hop land on whichever frontend the user actually came from --
    talo in prod, localhost in dev -- even for early errors that happen before
    OAuth state (and therefore return_to) is available."""
    base = (base or get_frontend_base_url()).rstrip("/")
    query = f"?{urlencode(params)}" if params else ""
    return redirect(f"{base}{path}{query}")


def _web_return_base(state: dict | None) -> str | None:
    """The frontend ORIGIN to send a web (cookie) sign-in back to, taken from a
    validated http/https ``return_to`` in state. Normalised to scheme://host so
    the dashboard path is appended cleanly even if return_to carried a path.
    Mobile deep-link schemes are handled separately (token-in-URL) and don't
    count here; None means _frontend_redirect falls back to
    get_frontend_base_url()."""
    return_to = (state or {}).get("return_to")
    if return_to and _origin_allowed(return_to) and not is_mobile_return(return_to):
        parsed = urlparse(return_to)
        return f"{parsed.scheme}://{parsed.netloc}"
    return None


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
        tokens = gauth.exchange_code(code, state["cv"], redirect_uri=state.get("redirect_uri"))
    except Exception:
        return _frontend_redirect("/", base=_web_return_base(state), auth_error="token_exchange_failed")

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


# --- Sign in with Apple (native id_token verification) — US-E1-API-4 --------
def _upsert_user_from_apple_claims(sub: str, email: str) -> tuple[User, bool]:
    """Find-or-create the user for an Apple ``sub``.

    Cross-provider consistency (US-E1-API-1): if the verified Apple email already
    belongs to a Google/password account, we LINK Apple to it rather than
    crashing on the unique-email index or creating a duplicate. Apple only sends
    the email on first authorization, so later logins match by ``sub`` alone.
    """
    user = User.objects(apple_subject_id=sub).first()
    if user is not None:
        if email and not user.email:
            user.email = email
        user.last_login_at = utcnow()
        user.save()
        return user, False

    if email:
        existing = User.objects(email=email).first()
        if existing is not None:
            existing.apple_subject_id = sub  # link Apple to the existing account
            existing.last_login_at = utcnow()
            existing.save()
            return existing, False

    user = User(
        apple_subject_id=sub,
        # Apple may withhold the email on repeat logins; keep a stable unique value.
        email=email or f"{sub}@privaterelay.appleid.local",
        last_login_at=utcnow(),
    )
    user.save()
    return user, True


@auth_bp.post("/apple/mobile")
@limiter.limit(_oauth_limit)
def apple_mobile_signin():
    """Exchange a native Apple identity token for an app session (Bearer JWT)."""
    if not current_app.config.get("APPLE_CLIENT_ID"):
        return jsonify({
            "error": "apple_not_configured",
            "message": "Apple Sign-In is not configured on the backend.",
        }), 503

    body = request.get_json(silent=True) or {}
    identity_token = body.get("identity_token")
    if not identity_token or not isinstance(identity_token, str):
        return jsonify({"error": "invalid_request",
                        "message": "identity_token is required."}), 400

    try:
        claims = apple_auth.verify_apple_identity_token(identity_token)
    except Exception:
        return jsonify({"error": "invalid_identity_token",
                        "message": "Apple identity token verification failed."}), 401

    sub = claims.get("sub")
    if not sub:
        return jsonify({"error": "invalid_identity_token",
                        "message": "Apple identity token is missing a subject."}), 401
    email = (claims.get("email") or "").strip().lower()

    user, created = _upsert_user_from_apple_claims(sub, email)
    return jsonify({
        "token": issue_session_token(user),
        "user": user.to_public_dict(),
        "created": created,
    }), 200


# --- Microsoft OAuth (connect Outlook calendar, read-only) — US-E1-API-3 ----
def _ms_config_error(missing: list[str]):
    return jsonify({
        "error": "oauth_not_configured",
        "message": "Microsoft OAuth is not configured on the backend.",
        "missing_config": missing,
    }), 503


@auth_bp.get("/login/microsoft")
@login_required
@limiter.limit(_oauth_limit)
def login_microsoft():
    """Start connecting the signed-in user's Outlook calendar. Returns the consent URL."""
    missing = msauth.missing_config()
    if missing:
        return _ms_config_error(missing)

    return_to = request.args.get("return_to")
    if return_to and not _origin_allowed(return_to):
        return jsonify({"error": "invalid_return_to",
                        "message": "return_to origin is not allowed."}), 400

    url, _ = msauth.build_authorization_url(
        flow=msauth.FLOW_CONNECT,
        user_id=str(g.current_user.id),
        service="outlook_calendar",
        login_hint=g.current_user.email,
        return_to=resolve_return_to(return_to),
        redirect_uri=_microsoft_redirect_uri(),
    )
    return jsonify({"authorization_url": url})


@auth_bp.get("/signin/microsoft")
@limiter.limit(_oauth_limit)
def signin_microsoft():
    """Start 'Continue with Microsoft'. Returns the consent URL for the frontend.

    Unlike ``/login/microsoft`` (which connects a calendar to an existing
    session), this creates or signs in a user. No session is required.
    """
    missing = msauth.missing_config()
    if missing:
        return _ms_config_error(missing)

    return_to = request.args.get("return_to")
    if return_to and not _origin_allowed(return_to):
        return jsonify({"error": "invalid_return_to",
                        "message": "return_to origin is not allowed."}), 400

    url, _ = msauth.build_authorization_url(
        flow=msauth.FLOW_SIGNIN,
        return_to=resolve_return_to(return_to),
        redirect_uri=_microsoft_redirect_uri(),
    )
    return jsonify({"authorization_url": url})


def _upsert_user_from_microsoft_claims(sub: str, email: str | None, name: str | None):
    """Find-or-create the user for a Microsoft ``oid``/``sub``.

    Cross-provider consistency, as with Apple: if the email already belongs to a
    Google/password account we LINK Microsoft to it rather than colliding on the
    unique-email index or creating a duplicate person.
    """
    user = User.objects(microsoft_subject_id=sub).first()
    if user is not None:
        if email and not user.email:
            user.email = email
        if name and not user.display_name:
            user.display_name = name
        user.last_login_at = utcnow()
        user.save()
        return user, False

    if email:
        existing = User.objects(email=email).first()
        if existing is not None:
            existing.microsoft_subject_id = sub  # link Microsoft to the existing account
            existing.display_name = existing.display_name or name
            existing.last_login_at = utcnow()
            existing.save()
            return existing, False

    user = User(
        microsoft_subject_id=sub,
        # A work account may expose only a UPN; keep a stable unique value.
        email=email or f"{sub}@microsoft.local",
        display_name=name,
        last_login_at=utcnow(),
    )
    user.save()
    return user, True


def _handle_microsoft_signin(state: dict, tokens: dict):
    """Turn a Microsoft id_token into an app session."""
    return_to = state.get("return_to")
    mobile_return = return_to if is_mobile_return(return_to) and _origin_allowed(return_to) else None
    web_base = _web_return_base(state)

    def fail(slug: str):
        if mobile_return:
            return _redirect_to_client(mobile_return, auth_error=slug)
        return _frontend_redirect("/", base=web_base, auth_error=slug)

    # The id_token came straight from Microsoft's token endpoint over TLS in
    # exchange for our client secret, so its claims are trusted unverified.
    claims = msauth.read_id_token_claims(tokens.get("id_token") or "")
    sub = claims.get("oid") or claims.get("sub")
    if not sub:
        return fail("no_id_token")

    email = (claims.get("email") or claims.get("preferred_username") or "").strip() or None
    try:
        user, _created = _upsert_user_from_microsoft_claims(sub, email, claims.get("name"))
    except Exception:
        return fail("invalid_id_token")

    token = issue_session_token(user)
    if mobile_return:
        return _redirect_to_client(mobile_return, token=token)

    resp = _frontend_redirect("/dashboard", base=web_base, signed_in="1")
    return set_session_cookie(resp, token)


@microsoft_oauth_bp.get("/oauth/callback")
@limiter.limit(_oauth_limit)
def microsoft_oauth_callback():
    """Microsoft redirect URI: validate state, exchange code, store the connection."""
    if request.args.get("error"):
        return _frontend_redirect("/", connect_error=request.args.get("error"))

    code = request.args.get("code")
    state_raw = request.args.get("state")
    if not code or not state_raw:
        return _frontend_redirect("/", connect_error="missing_code_or_state")

    try:
        state = msauth.read_state(state_raw)  # forged/expired -> raises (CSRF guard)
    except Exception:
        return _frontend_redirect("/", connect_error="invalid_state")

    # Only now is the flow known, so failures below can name the right error param.
    is_signin = state.get("flow") == msauth.FLOW_SIGNIN
    error_key = "auth_error" if is_signin else "connect_error"

    # Redeem for exactly the scopes this flow consented to, never the union: a
    # sign-in code redeemed for Calendars.Read is rejected by Microsoft. States
    # minted before scopes were recorded fall back on the flow, not on _scopes().
    scopes = state.get("scopes") or (msauth.SIGNIN_SCOPES if is_signin else None)
    try:
        tokens = msauth.exchange_code(
            code, state["cv"], scopes=scopes, redirect_uri=state.get("redirect_uri")
        )
    except Exception:
        return _frontend_redirect(
            "/", base=_web_return_base(state), **{error_key: "token_exchange_failed"}
        )

    if is_signin:
        return _handle_microsoft_signin(state, tokens)

    # Connect: the encrypted state is unforgeable, so trusting its user_id is safe.
    user = User.objects(id=state.get("user_id")).first() if state.get("user_id") else None
    if user is None:
        return _frontend_redirect("/", base=_web_return_base(state), connect_error="session_mismatch")

    account_id, email = msauth.account_identity(tokens)
    mismatch = msauth.connect_identity_mismatch(user, account_id=account_id, email=email)
    if mismatch:
        log.warning(
            "microsoft connect: account mismatch user_ms_sub=%s connected_oid=%s "
            "user_email=%s connected_email=%s",
            getattr(user, "microsoft_subject_id", None),
            account_id,
            user.email,
            email,
        )
        return_to = state.get("return_to")
        if is_mobile_return(return_to) and _origin_allowed(return_to):
            return redirect_to_client(return_to, connect_error=mismatch, service=state.get("service"))
        return _frontend_redirect(
            "/dashboard",
            base=_web_return_base(state),
            connect_error=mismatch,
            service=state.get("service"),
        )

    granted = msauth.granted_scope_list(tokens)
    account = token_manager.save_connection(
        user=user,
        provider="microsoft",
        provider_account_id=account_id or email or "microsoft",
        refresh_token=tokens.get("refresh_token"),
        scopes=granted,
        access_token=tokens.get("access_token"),
        expires_in=tokens.get("expires_in"),
    )

    # Microsoft often returns a 200 token response even when admin-only Graph
    # scopes (Teams Chat.*, Channel.*) were stripped. Without this check the
    # client sees connected=… then listConnections still reports not linked.
    from app.integrations.core import scope_registry

    service = state.get("service") or "outlook_calendar"
    required = scope_registry.required_scopes_for(service)
    if required and not account.has_scopes(required):
        log.warning(
            "microsoft connect: service=%s missing required scopes=%s granted=%s",
            service,
            required,
            account.granted_scopes,
        )
        return_to = state.get("return_to")
        # Teams Graph permissions need Global Admin consent (and a work account).
        error = (
            "teams_admin_consent_required"
            if service == "microsoft_teams"
            else "scopes_not_granted"
        )
        if is_mobile_return(return_to) and _origin_allowed(return_to):
            return redirect_to_client(return_to, connect_error=error, service=service)
        return _frontend_redirect(
            "/dashboard", base=_web_return_base(state), connect_error=error, service=service
        )

    # Kick off an initial knowledge backfill for the newly-connected service(s).
    # Best-effort and feature-gated — never block or fail the OAuth redirect.
    try:
        from app.tasks import sync_queue

        sync_queue.enqueue_initial_sync(user)
    except Exception:  # noqa: BLE001
        log.warning("microsoft connect: initial knowledge sync enqueue failed", exc_info=True)

    return_to = state.get("return_to")
    if is_mobile_return(return_to) and _origin_allowed(return_to):
        return redirect_to_client(return_to, connected=service)
    return _frontend_redirect("/dashboard", base=_web_return_base(state), connected=service)


def _handle_signin(tokens: dict, granted: list[str], state: dict | None = None):
    state = state or {}
    return_to = state.get("return_to")
    # A native app (talofrontend://) can't receive a cookie, so it gets the
    # token in the URL. A web frontend keeps the httpOnly-cookie flow and is
    # sent back to its own origin (return_to) rather than a fixed FRONTEND_URL.
    mobile_return = return_to if is_mobile_return(return_to) and _origin_allowed(return_to) else None
    web_base = _web_return_base(state)

    def fail(slug: str):
        if mobile_return:
            return _redirect_to_client(mobile_return, auth_error=slug)
        return _frontend_redirect("/", base=web_base, auth_error=slug)

    id_token = tokens.get("id_token")
    if not id_token:
        return fail("no_id_token")
    # The frontend only ever sees "invalid_id_token", so log which of the two
    # very different failures actually happened: a rejected Google token (bad
    # audience, clock skew, cert fetch) vs. a DB error persisting the user (e.g.
    # a stale sparse=false google_subject_id index -> IndexKeySpecsConflict).
    try:
        claims = gauth.verify_id_token(id_token)
    except Exception:
        log.warning("google sign-in: id_token verification failed", exc_info=True)
        return fail("invalid_id_token")
    try:
        user, _created = _upsert_user_from_google_claims(claims)
    except Exception:
        log.exception("google sign-in: could not persist user from verified claims")
        return fail("invalid_id_token")

    token = issue_session_token(user)
    if mobile_return:
        return _redirect_to_client(mobile_return, token=token)

    resp = _frontend_redirect("/dashboard", base=web_base, signed_in="1")
    return set_session_cookie(resp, token)


def _handle_connect(state: dict, tokens: dict, granted: list[str]):
    return_to = state.get("return_to")
    mobile_return = return_to if is_mobile_return(return_to) and origin_allowed(return_to) else None
    web_base = _web_return_base(state)
    state_user_id = state.get("user_id")

    if mobile_return:
        # Native app: no session cookie, so trust the unforgeable state's user_id.
        if not state_user_id:
            return redirect_to_client(mobile_return, connect_error="session_mismatch")
        user = User.objects(id=state_user_id).first()
        if user is None:
            return redirect_to_client(mobile_return, connect_error="session_mismatch")
    else:
        user = get_current_user()
        if user is None or str(user.id) != str(state_user_id):
            return _frontend_redirect("/dashboard", base=web_base, connect_error="session_mismatch")

    # Prefer the Google account that matches Talo sign-in. Chrome Custom Tabs
    # often complete consent as a different Chrome-session account; reject that
    # so we never store the wrong grant under this user.
    claims = None
    if tokens.get("id_token"):
        try:
            claims = gauth.verify_id_token(tokens["id_token"])
        except Exception:
            claims = None
    mismatch = gauth.connect_identity_mismatch(user, claims)
    if mismatch:
        log.warning(
            "google connect: account mismatch user_sub=%s connected_sub=%s user_email=%s",
            user.google_subject_id,
            (claims or {}).get("sub"),
            user.email,
        )
        if mobile_return:
            return redirect_to_client(mobile_return, connect_error=mismatch)
        return _frontend_redirect(
            "/dashboard", base=web_base, connect_error=mismatch
        )

    connected_sub = (claims or {}).get("sub")
    sub = connected_sub or user.google_subject_id

    scopes_to_store = [gauth.normalize_google_scope(s) for s in granted if s]
    if not scopes_to_store:
        scopes_to_store = gauth.resolve_granted_scopes(tokens)

    token_manager.save_connection(
        user=user,
        provider_account_id=sub,
        refresh_token=tokens.get("refresh_token"),
        scopes=scopes_to_store,
        access_token=tokens.get("access_token"),
        expires_in=tokens.get("expires_in"),
    )

    service = state.get("service") or "google"
    if mobile_return:
        return redirect_to_client(
            mobile_return,
            connected=service,
            token=issue_session_token(user),
        )
    return _frontend_redirect("/dashboard", base=web_base, connected=service)
