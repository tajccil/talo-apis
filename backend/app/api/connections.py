"""Connection management API: list/connect/disconnect Google services.

Per-service connection uses incremental authorization -- each "Connect" only
requests that service's scopes, added to one accumulating Google grant.
"""
from __future__ import annotations

from flask import Blueprint, current_app, g, jsonify, request

from app.auth.client_redirect import origin_allowed
from app.auth.session import login_required
from app.extensions import limiter
from app.integrations.core import permission_policy as pp
from app.integrations.core import scope_registry
from app.integrations.google import auth as gauth
from app.integrations.google import registry

connections_bp = Blueprint("connections", __name__, url_prefix="/api/connections")


def _oauth_limit():
    return current_app.config["OAUTH_RATE_LIMIT"]


def _oauth_config_error(missing: list[str]):
    return jsonify({
        "error": "oauth_not_configured",
        "message": "Google OAuth is not configured on the backend.",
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

    missing = gauth.missing_oauth_config()
    if missing:
        return _oauth_config_error(missing)

    body = request.get_json(silent=True) or {}
    return_to = body.get("return_to")
    if return_to and not origin_allowed(return_to):
        return jsonify({
            "error": "invalid_return_to",
            "message": "return_to origin is not allowed.",
        }), 400

    # Incremental authorization: request ONLY this service's scopes.
    url, _ = gauth.build_authorization_url(
        flow=gauth.FLOW_CONNECT,
        scopes=svc.scopes,
        user_id=str(g.current_user.id),
        service=service,
        login_hint=g.current_user.email,
        return_to=return_to,
    )
    return jsonify({"requires_oauth": True, "authorization_url": url})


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
    """Full disconnect: revoke the Google grant and delete stored tokens."""
    from app.integrations.core import token_manager

    account = pp.get_connected_account(g.current_user)
    if account is None:
        return jsonify({"ok": True, "message": "No connected Google account."})
    token_manager.revoke_account(account)
    return jsonify({"ok": True, "message": "Google account disconnected and tokens removed."})
