"""Connection management API: list/connect/disconnect connectable services.

Services span providers. Google uses incremental authorization -- each "Connect"
adds that service's scopes to one accumulating Google grant. Microsoft keeps its
own separate grant. Which consent screen a user sees is decided by the service's
``provider``, never by how they signed in.
"""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse

from flask import Blueprint, current_app, g, jsonify, request

from app.auth.client_redirect import backend_redirect_uri, origin_allowed, resolve_return_to
from app.auth.session import login_required
from app.extensions import limiter
from app.integrations.core import permission_policy as pp
from app.integrations.core import registry, scope_registry
from app.integrations.google import auth as gauth
from app.integrations.microsoft import auth as msauth
from app.models import ConnectedAccount

connections_bp = Blueprint("connections", __name__, url_prefix="/api/connections")


def _oauth_limit():
    return current_app.config["OAUTH_RATE_LIMIT"]


def _oauth_config_error(provider_label: str, missing: list[str]):
    return jsonify({
        "error": "oauth_not_configured",
        "message": f"{provider_label} OAuth is not configured on the backend.",
        "missing_config": missing,
    }), 503


@connections_bp.get("")
@login_required
def list_connections():
    """Status for every dashboard card, derived from the connector interface."""
    cards = [connector.connection_status() for connector in registry.all_connectors(g.current_user)]
    return jsonify({"connections": cards})


@connections_bp.get("/<service>/capabilities")
@login_required
def capabilities(service: str):
    connector = registry.get_connector(service, g.current_user)
    if connector is None:
        return jsonify({"error": "unknown_service"}), 404
    return jsonify({"service": service, "capabilities": connector.list_capabilities()})


@connections_bp.post("/<service>/connect")
@login_required
@limiter.limit(_oauth_limit)
def connect(service: str):
    svc = scope_registry.get_service(service)
    if svc is None:
        return jsonify({"error": "unknown_service"}), 404
    if not svc.requires_oauth:
        # Maps etc. -- nothing to authorize; availability is server-side.
        connector = registry.get_connector(service, g.current_user)
        return jsonify({"requires_oauth": False, "status": connector.connection_status()})

    body = request.get_json(silent=True) or {}
    return_to = body.get("return_to")
    if return_to and not origin_allowed(return_to):
        return jsonify({
            "error": "invalid_return_to",
            "message": "return_to origin is not allowed.",
        }), 400

    # Each provider has its own grant and its own consent screen. Connecting
    # Outlook must never send the user to Google, and vice versa.
    if svc.provider == scope_registry.MICROSOFT:
        missing = msauth.missing_config()
        if missing:
            return _oauth_config_error("Microsoft", missing)
        # Incremental consent: request ONLY this service's scopes. Microsoft
        # merges them into the single Microsoft grant, so connecting Mail after
        # Calendar (or vice versa) keeps both.
        url, _ = msauth.build_authorization_url(
            flow=msauth.FLOW_CONNECT,
            user_id=str(g.current_user.id),
            connect_scopes=svc.scopes,
            service=service,
            login_hint=g.current_user.email,
            return_to=resolve_return_to(return_to),
            redirect_uri=backend_redirect_uri(
                "/api/microsoft/oauth/callback",
                current_app.config["MICROSOFT_OAUTH_REDIRECT_URI"],
            ),
        )
        query = parse_qs(urlparse(url).query)
        current_app.logger.info(
            "microsoft connect auth url has login_hint=%s prompt=%s domain_hint=%s service=%s",
            (query.get("login_hint") or [None])[0],
            (query.get("prompt") or [None])[0],
            (query.get("domain_hint") or [None])[0],
            service,
        )
        return jsonify({
            "requires_oauth": True,
            "authorization_url": url,
            "provider": svc.provider,
            "scopes": list(svc.scopes),
        })

    missing = gauth.missing_oauth_config()
    if missing:
        return _oauth_config_error("Google", missing)

    # Incremental authorization: request ONLY this service's scopes.
    url, _ = gauth.build_authorization_url(
        flow=gauth.FLOW_CONNECT,
        scopes=svc.scopes,
        user_id=str(g.current_user.id),
        service=service,
        login_hint=g.current_user.email,
        return_to=resolve_return_to(return_to),
        redirect_uri=backend_redirect_uri(
            "/api/google/oauth/callback", current_app.config["GOOGLE_OAUTH_REDIRECT_URI"]
        ),
    )
    query = parse_qs(urlparse(url).query)
    current_app.logger.info(
        "google connect auth url has login_hint=%s prompt=%s hd=%s service=%s",
        (query.get("login_hint") or [None])[0],
        (query.get("prompt") or [None])[0],
        (query.get("hd") or [None])[0],
        service,
    )
    return jsonify({
        "requires_oauth": True,
        "authorization_url": url,
        "provider": svc.provider,
        "scopes": list(svc.scopes),
        "native_connect_supported": True,
    })


@connections_bp.post("/<service>/connect/native")
@login_required
@limiter.limit(_oauth_limit)
def connect_native(service: str):
    """Merge Google scopes from a Play Services ``serverAuthCode`` (no Custom Tab).

    Same account surface as native Google Sign-In — avoids Chrome picking a
    different Gmail session than the Talo JWT.
    """
    svc = scope_registry.get_service(service)
    if svc is None:
        return jsonify({"error": "unknown_service"}), 404
    if svc.provider != scope_registry.GOOGLE or not svc.requires_oauth:
        return jsonify({
            "error": "native_connect_unsupported",
            "message": "Native connect is only supported for Google OAuth services.",
        }), 400

    missing = gauth.missing_oauth_config()
    if missing:
        return _oauth_config_error("Google", missing)

    body = request.get_json(silent=True) or {}
    server_auth_code = body.get("server_auth_code")
    id_token = body.get("id_token")
    if not server_auth_code or not isinstance(server_auth_code, str):
        return jsonify({
            "error": "invalid_request",
            "message": "server_auth_code is required.",
        }), 400

    claims = None
    if id_token and isinstance(id_token, str):
        try:
            claims = gauth.verify_id_token(id_token)
        except Exception:
            return jsonify({
                "error": "invalid_id_token",
                "message": "Google id_token verification failed.",
            }), 401
        mismatch = gauth.connect_identity_mismatch(g.current_user, claims)
        if mismatch:
            return jsonify({
                "error": mismatch,
                "message": "Pick the same Google account you use to sign in to Talo.",
            }), 409

    try:
        tokens = gauth.exchange_server_auth_code(server_auth_code)
    except Exception:
        current_app.logger.warning(
            "google native connect: server_auth_code exchange failed",
            exc_info=True,
        )
        return jsonify({
            "error": "token_exchange_failed",
            "message": "Could not exchange the Google authorization code.",
        }), 400

    if not claims and tokens.get("id_token"):
        try:
            claims = gauth.verify_id_token(tokens["id_token"])
        except Exception:
            claims = None
        mismatch = gauth.connect_identity_mismatch(g.current_user, claims)
        if mismatch:
            return jsonify({
                "error": mismatch,
                "message": "Pick the same Google account you use to sign in to Talo.",
            }), 409

    # Only persist scopes Google actually issued. Inventing svc.scopes here made
    # has_service() true while the access token lacked them → chat false
    # "connected but you haven't granted…".
    granted = gauth.resolve_granted_scopes(tokens)
    required = [
        gauth.normalize_google_scope(s)
        for s in scope_registry.required_scopes_for(service)
    ]
    granted_set = set(granted)
    if required and not all(r in granted_set for r in required):
        missing = [r for r in required if r not in granted_set]
        current_app.logger.warning(
            "google native connect: service=%s missing scopes=%s granted=%s",
            service,
            missing,
            granted,
        )
        return jsonify({
            "error": "missing_scope",
            "message": (
                f"{svc.label} authorization finished, but Google did not grant "
                "the required permission. Tap Link again and approve all requested access."
            ),
            "missing": missing,
            "granted": granted,
        }), 409

    sub = (claims or {}).get("sub") or g.current_user.google_subject_id
    if not sub:
        return jsonify({
            "error": "invalid_id_token",
            "message": "Could not determine the Google account subject.",
        }), 400

    from app.integrations.core import token_manager

    # Persist scopes Google returned on this code exchange. A new refresh_token
    # replaces prior granted_scopes (see token_manager.save_connection).
    token_manager.save_connection(
        user=g.current_user,
        provider_account_id=sub,
        refresh_token=tokens.get("refresh_token"),
        scopes=granted,
        access_token=tokens.get("access_token"),
        expires_in=tokens.get("expires_in"),
    )

    try:
        from app.tasks import sync_queue

        sync_queue.enqueue_initial_sync(g.current_user)
    except Exception:  # noqa: BLE001
        current_app.logger.warning(
            "google native connect: initial knowledge sync enqueue failed",
            exc_info=True,
        )

    connector = registry.get_connector(service, g.current_user)
    return jsonify({
        "requires_oauth": False,
        "connected": True,
        "service": service,
        "status": connector.connection_status() if connector else None,
    })


@connections_bp.post("/<service>/disconnect")
@login_required
def disconnect(service: str):
    connector = registry.get_connector(service, g.current_user)
    if connector is None:
        return jsonify({"error": "unknown_service"}), 404
    return jsonify(connector.disconnect())


@connections_bp.post("/account/revoke")
@login_required
def revoke_account():
    """Full disconnect: revoke every provider grant and delete stored tokens.

    "Disconnect everything" must mean everything. Revoking only Google would
    leave a live Microsoft grant and its encrypted refresh token behind.
    """
    from app.integrations.core import token_manager

    accounts = ConnectedAccount.objects(user_id=str(g.current_user.id))
    revoked = sorted({account.provider for account in accounts})
    for account in accounts:
        token_manager.revoke_account(account)

    if not revoked:
        return jsonify({"ok": True, "revoked": [], "message": "No connected accounts."})
    return jsonify({
        "ok": True,
        "revoked": revoked,
        "message": f"Disconnected: {', '.join(revoked)}. Stored tokens removed.",
    })
