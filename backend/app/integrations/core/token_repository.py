"""Pure Mongo data access for OAuth token state.

No business logic, no locking, no HTTP -- ``token_service.py`` is the only
caller. Keeping this separate is what makes the token service swappable
(e.g. a Redis-backed repository later) without touching the locking or
refresh-orchestration logic.
"""
from __future__ import annotations

from datetime import timezone

from app.integrations.core import crypto
from app.models.connected_account import ConnectedAccount
from app.models.types import utcnow


def read_access_token(account: ConnectedAccount) -> tuple[str | None, object | None]:
    """The account's current ``(access_token, expiry)``, fresh from Mongo and
    decrypted -- reloaded every call so a concurrent refresh by another
    worker is picked up immediately, not read from a stale in-memory copy.
    """
    account.reload()
    if not account.encrypted_access_token or not account.token_expiry:
        return None, None
    expiry = account.token_expiry
    if expiry.tzinfo is None:
        # MongoDB/BSON round-trips datetimes as naive UTC; utcnow() (and every
        # expiry this module ever writes) is timezone-aware, so re-attach UTC
        # rather than leave the two sides of every comparison mismatched.
        expiry = expiry.replace(tzinfo=timezone.utc)
    return crypto.decrypt(account.encrypted_access_token), expiry


def write_access_token(account: ConnectedAccount, access_token: str, expiry) -> None:
    """Used only right after issuing the very first token for a brand-new
    connection (``save_connection``) -- the normal refresh path is
    ``persist_refresh``, which also handles refresh-token rotation."""
    account.encrypted_access_token = crypto.encrypt(access_token)
    account.token_expiry = expiry
    account.updated_at = utcnow()
    account.save()


def persist_refresh(account: ConnectedAccount, *, access_token: str, refresh_token: str | None,
                     expiry, presented_refresh_token: str) -> None:
    """Persist a successful refresh: the rotated refresh token (Microsoft
    issues a new one on every use; Google usually omits the key, so the
    stored one is left alone), the fresh access token, and a bumped version
    so any reader can tell a stale token apart from the current one.
    """
    if refresh_token and refresh_token != presented_refresh_token:
        account.encrypted_refresh_token = crypto.encrypt(refresh_token)
    account.encrypted_access_token = crypto.encrypt(access_token)
    account.token_expiry = expiry
    account.token_version = (account.token_version or 0) + 1
    account.updated_at = utcnow()
    account.save()


def clear_access_token(account: ConnectedAccount) -> None:
    """Force the next read to trigger a fresh refresh — used both when a 401
    reveals a stored token is already dead, and when an account is revoked."""
    account.encrypted_access_token = None
    account.token_expiry = None
    account.save()
