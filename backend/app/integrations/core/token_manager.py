"""Connected-account lifecycle: create/update on connect, forget a service's
scopes, revoke a grant entirely.

The actual "return a valid access token without racing other gunicorn
workers" logic lives in ``token_service.py`` (backed by ``token_repository.py``
+ ``token_lock.py``) — this module is the stable facade every connector and
route already imports (``get_access_token``, ``invalidate_access_token``),
kept so none of them (nor the account-lifecycle functions below, which never
had a race condition to begin with) needed to change.
"""
from __future__ import annotations

from datetime import timedelta

import requests

from app.integrations.core import crypto, scope_registry, token_repository, token_service
from app.models import CONNECTION_ACTIVE, ConnectedAccount
from app.models.types import utcnow

GOOGLE = "google"
MICROSOFT = "microsoft"

REVOKE_URI = "https://oauth2.googleapis.com/revoke"


def save_connection(
    *,
    user,
    provider_account_id: str,
    refresh_token: str | None,
    scopes: list[str],
    access_token: str | None = None,
    expires_in: int | None = None,
    provider: str = "google",
) -> ConnectedAccount:
    """Create or update the user's connected account, merging granted scopes."""
    account = ConnectedAccount.objects(
        user_id=str(user.id),
        provider=provider,
        provider_account_id=provider_account_id,
    ).first()

    if account is None:
        account = ConnectedAccount(
            user_id=str(user.id),
            provider=provider,
            provider_account_id=provider_account_id,
            granted_scopes=[],
        )

    if refresh_token:
        account.encrypted_refresh_token = crypto.encrypt(refresh_token)
        # A new refresh token is authoritative for the grant. Merging with prior
        # Mongo scopes caused phantom "connected" services after incremental
        # native Link replaced the RT with a narrower scope set.
        account.granted_scopes = sorted(set(scopes or []))
    else:
        # Access-token-only update (no new RT): keep accumulating scopes.
        account.granted_scopes = sorted(set(account.granted_scopes or []) | set(scopes or []))
    account.connection_status = CONNECTION_ACTIVE

    expiry = None
    if expires_in:
        expiry = utcnow() + timedelta(seconds=int(expires_in))
        account.token_expiry = expiry

    account.updated_at = utcnow()
    account.save()

    if access_token and expiry:
        token_repository.write_access_token(account, access_token, expiry)

    return account


def get_access_token(account: ConnectedAccount) -> str:
    """Return a valid access token, refreshing (at most once across every
    worker) if needed. See ``token_service.get_valid_access_token``."""
    return token_service.get_valid_access_token(account)


def invalidate_access_token(account: ConnectedAccount) -> None:
    """Drop this account's stored access token so the next call mints a fresh
    one.

    Each gunicorn worker used to keep this in its own process memory, so one
    worker could still be holding a token another worker's refresh had
    already superseded. A provider 401 is the signal that happened; call this
    and retry once rather than trusting what's cached.
    """
    token_repository.clear_access_token(account)


def revoke_account(account: ConnectedAccount) -> None:
    """Revoke the upstream grant where possible, then delete the connection.

    Only Google exposes a token-revocation endpoint. Microsoft has none, and
    posting its refresh token to Google's would hand a live Microsoft credential
    to the wrong provider -- so Microsoft accounts are dropped locally and the
    user revokes at account.microsoft.com if they want the grant gone upstream.
    """
    if account.provider == GOOGLE and account.encrypted_refresh_token:
        try:
            refresh_token = crypto.decrypt(account.encrypted_refresh_token)
            requests.post(REVOKE_URI, params={"token": refresh_token}, timeout=15)
        except Exception:
            # Best-effort: even if remote revoke fails, we still delete locally.
            pass
    token_repository.clear_access_token(account)
    account.delete()


def forget_service_scopes(account: ConnectedAccount, service_key: str) -> ConnectedAccount | None:
    """Remove one service's scopes from the stored grant (per-service disconnect).

    If no service scopes remain, revoke the entire Google grant.
    """
    service_scopes = set(scope_registry.scopes_for(service_key))
    remaining = [s for s in (account.granted_scopes or []) if s not in service_scopes]

    # Are any data-access scopes left (ignoring pure sign-in scopes)?
    data_scopes = set(remaining) - set(scope_registry.SIGNIN_SCOPES)
    if not data_scopes:
        revoke_account(account)
        return None

    account.granted_scopes = sorted(remaining)
    account.updated_at = utcnow()
    account.save()
    return account


def _drop_cache(account: ConnectedAccount) -> None:
    """Back-compat alias for tests: the "cache" is now the account's own
    Mongo-stored access token, not an in-process dict."""
    token_repository.clear_access_token(account)
