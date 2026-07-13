"""Authorization checks shared by REST, automation, and MCP layers.

Enforces: the user owns the resource, the service is connected, and the
required scopes were granted. Write actions are gated by an explicit
confirmation flag enforced at the call sites (API / automation / MCP).
"""
from __future__ import annotations

from app.integrations.core import scope_registry
from app.models import CONNECTION_ACTIVE, ConnectedAccount


class IntegrationError(Exception):
    """Base for connector/permission errors. Carries an HTTP-ish status."""

    status_code = 400
    code = "integration_error"

    def __init__(self, message: str, **extra):
        super().__init__(message)
        self.message = message
        self.extra = extra

    def to_dict(self) -> dict:
        return {"error": self.code, "message": self.message, **self.extra}


class NotConnectedError(IntegrationError):
    status_code = 409
    code = "not_connected"


class MissingScopeError(IntegrationError):
    status_code = 403
    code = "missing_scope"


class ConfirmationRequiredError(IntegrationError):
    status_code = 412
    code = "confirmation_required"


class OwnershipError(IntegrationError):
    status_code = 404  # do not reveal existence of other users' resources
    code = "not_found"


class MapsNotConfiguredError(IntegrationError):
    status_code = 503
    code = "maps_not_configured"


class UpstreamServiceError(IntegrationError):
    status_code = 502
    code = "upstream_service_error"


def get_connected_account(user, provider: str = "google") -> ConnectedAccount | None:
    return ConnectedAccount.objects(user_id=str(user.id), provider=provider).first()


def service_available(config, service_key: str) -> bool:
    """Whether the service is usable on the *server* at all (config-wise).

    For API-key services (Maps/Weather) this is False when the configured key is
    missing — unlike :func:`has_service`, which only reflects per-user OAuth and
    always returns True for non-OAuth services. Callers use this to fail early
    with a friendly message instead of surfacing a raw "not configured" error.
    """
    svc = scope_registry.get_service(service_key)
    if svc is None:
        return False
    if svc.api_key_env:
        return bool(config.get(svc.api_key_env))
    return True  # OAuth availability is per-user; see has_service()


def has_service(user, service_key: str) -> bool:
    svc = scope_registry.get_service(service_key)
    if svc is None:
        return False
    if not svc.requires_oauth:
        return True  # e.g. maps (api-key based); availability checked elsewhere
    # Each provider has its own grant: a Google connection says nothing about Outlook.
    account = get_connected_account(user, provider=svc.provider)
    if not account or account.connection_status != CONNECTION_ACTIVE:
        return False
    return account.has_scopes(scope_registry.required_scopes_for(service_key))


def require_connected_service(user, service_key: str) -> ConnectedAccount | None:
    svc = scope_registry.get_service(service_key)
    if svc is None:
        raise IntegrationError(f"Unknown service '{service_key}'.")
    if not svc.requires_oauth:
        return None
    account = get_connected_account(user, provider=svc.provider)
    if not account or account.connection_status != CONNECTION_ACTIVE:
        raise NotConnectedError(f"{svc.label} is not connected.", service=service_key)
    required = scope_registry.required_scopes_for(service_key)
    if not account.has_scopes(required):
        missing = [s for s in required if s not in set(account.granted_scopes or [])]
        raise MissingScopeError(
            f"{svc.label} is connected but missing required permissions. Reconnect to grant them.",
            service=service_key,
            missing=missing,
        )
    return account


def require_scopes(user, service_key: str, scopes: list[str]) -> ConnectedAccount | None:
    """Like :func:`require_connected_service`, but checks a SPECIFIC scope
    list rather than ``required_scopes_for``'s single "is this service
    connected at all" scope.

    ``required_scopes_for`` deliberately only requires the first scope in a
    service's list (e.g. ``gmail.readonly``) so read-only usage isn't blocked
    by write scopes the user never needed. That means a capability needing a
    stronger scope (``gmail.send`` to actually send mail, not just read/draft)
    must check for it explicitly before attempting the call — otherwise the
    user sails through an entire slot-filling conversation only to have the
    provider itself reject the request with a raw, unhelpful scope error.
    """
    svc = scope_registry.get_service(service_key)
    if svc is None:
        raise IntegrationError(f"Unknown service '{service_key}'.")
    if not svc.requires_oauth or not scopes:
        return None
    account = get_connected_account(user, provider=svc.provider)
    if not account or account.connection_status != CONNECTION_ACTIVE:
        raise NotConnectedError(f"{svc.label} is not connected.", service=service_key)
    if not account.has_scopes(scopes):
        missing = [s for s in scopes if s not in set(account.granted_scopes or [])]
        raise MissingScopeError(
            f"{svc.label} is connected, but you haven't granted permission for this specific "
            "action yet. Reconnect and approve the additional permission to continue.",
            service=service_key,
            missing=missing,
        )
    return account


def ensure_owner(user, resource_user_id) -> None:
    """Raise if the resource does not belong to the current user."""
    if str(getattr(resource_user_id, "id", resource_user_id)) != str(user.id):
        raise OwnershipError("Resource not found.")
