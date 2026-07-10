"""Token lifecycle for connected accounts.

- Stores refresh tokens ENCRYPTED (never plaintext, never returned to clients).
- Mints short-lived access tokens on demand and caches them in-process.
- Handles refresh, expiry, revocation, and per-service "forget".

Access tokens are cached per worker process in memory only; they are never
persisted. Multiple gunicorn workers will each refresh independently, which is
allowed by Google.
"""
from __future__ import annotations

import threading
from datetime import timedelta

import requests
from flask import current_app

from app.integrations.core import crypto, scope_registry
from app.integrations.core.permission_policy import NotConnectedError
from app.models import CONNECTION_ACTIVE, CONNECTION_REVOKED, ConnectedAccount
from app.models.types import utcnow

GOOGLE = "google"
MICROSOFT = "microsoft"

TOKEN_URI = "https://oauth2.googleapis.com/token"
REVOKE_URI = "https://oauth2.googleapis.com/revoke"

# in-process cache: account_id -> (access_token, expiry_datetime)
_access_cache: dict[str, tuple[str, object]] = {}
_cache_lock = threading.Lock()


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

    merged = sorted(set(account.granted_scopes or []) | set(scopes or []))
    account.granted_scopes = merged
    account.connection_status = CONNECTION_ACTIVE

    expiry = None
    if expires_in:
        expiry = utcnow() + timedelta(seconds=int(expires_in))
        account.token_expiry = expiry

    account.updated_at = utcnow()
    account.save()

    if access_token and expiry:
        with _cache_lock:
            _access_cache[str(account.id)] = (access_token, expiry)

    return account


def get_access_token(account: ConnectedAccount) -> str:
    """Return a valid access token, refreshing if needed."""
    key = str(account.id)
    now = utcnow()
    with _cache_lock:
        cached = _access_cache.get(key)
    if cached and cached[1] > now + timedelta(seconds=30):
        return cached[0]

    token, expiry = _refresh_access_token(account)
    with _cache_lock:
        _access_cache[key] = (token, expiry)
    return token


def _refresh_access_token(account: ConnectedAccount) -> tuple[str, object]:
    if not account.encrypted_refresh_token:
        raise NotConnectedError("No refresh token stored for this account; reconnect required.")
    refresh_token = crypto.decrypt(account.encrypted_refresh_token)

    if account.provider == MICROSOFT:
        data = _refresh_microsoft(account, refresh_token)
    else:
        data = _refresh_google(account, refresh_token)

    # Microsoft ROTATES refresh tokens: the presented one is now dead and the
    # response carries its replacement. Google usually omits the key entirely.
    rotated = data.get("refresh_token")
    if rotated and rotated != refresh_token:
        account.encrypted_refresh_token = crypto.encrypt(rotated)

    token = data["access_token"]
    expiry = utcnow() + timedelta(seconds=int(data.get("expires_in", 3600)))
    account.token_expiry = expiry
    account.updated_at = utcnow()
    account.save()
    return token, expiry


def _mark_revoked(account: ConnectedAccount) -> None:
    account.connection_status = CONNECTION_REVOKED
    account.save()
    _drop_cache(account)


def _refresh_google(account: ConnectedAccount, refresh_token: str) -> dict:
    resp = requests.post(
        TOKEN_URI,
        data={
            "client_id": current_app.config["GOOGLE_OAUTH_CLIENT_ID"],
            "client_secret": current_app.config["GOOGLE_OAUTH_CLIENT_SECRET"],
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        },
        timeout=15,
    )
    if resp.status_code == 400 and "invalid_grant" in resp.text:
        _mark_revoked(account)
        raise NotConnectedError("Google connection was revoked or expired; please reconnect.")
    resp.raise_for_status()
    return resp.json()


def _refresh_microsoft(account: ConnectedAccount, refresh_token: str) -> dict:
    # Imported lazily: core must not depend on a provider package at import time.
    from app.integrations.microsoft import auth as ms_auth

    try:
        return ms_auth.refresh_access_token(refresh_token)
    except NotConnectedError:
        _mark_revoked(account)
        raise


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
    _drop_cache(account)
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
    with _cache_lock:
        _access_cache.pop(str(account.id), None)
