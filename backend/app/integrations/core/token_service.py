"""Cross-process-safe access-token retrieval for connected accounts.

The root cause this fixes: with several gunicorn workers, an in-process cache
cannot be the source of truth for a token another worker may already have
refreshed. Microsoft rotates refresh tokens on every use, so a token another
worker's cache is still holding isn't just *stale* -- Microsoft has already
killed the refresh token behind it, and the next request through that worker
gets a 401. Google runs behind the exact same workers with the exact same
class of bug, so this fixes both providers in one place.

Mongo (via ``token_repository``) is the one source of truth here, and
``token_lock`` coordinates refreshes across processes: only the worker that
wins the lock talks to the provider; everyone else polls the repository for
the winner's result instead of racing a redundant refresh of their own.

``token_manager.py`` is the stable public facade every connector/route
already imports (``get_access_token`` etc.) — this module does the actual
work; nothing outside ``token_manager.py`` should import this module directly.
"""
from __future__ import annotations

import logging
import time
import uuid
from datetime import timedelta

import requests
from flask import current_app

from app.integrations.core import crypto, token_lock, token_repository
from app.integrations.core.permission_policy import NotConnectedError, UpstreamServiceError
from app.models.types import utcnow

log = logging.getLogger(__name__)

GOOGLE = "google"
MICROSOFT = "microsoft"

TOKEN_URI = "https://oauth2.googleapis.com/token"

_SAFETY_BUFFER_SECONDS = 30  # treat a token as "expired" this long before it truly is
_LOCK_TTL_SECONDS = 15  # generous for one token-endpoint round trip
_LOCK_WAIT_TIMEOUT_SECONDS = 10  # a loser waits at most this long before giving up
_POLL_INTERVAL_SECONDS = 0.15


def get_valid_access_token(account) -> str:
    """Return a valid access token for this account, refreshing if needed —
    safely, even with several gunicorn workers handling this account's
    requests at the same moment.
    """
    log.info("token_service: loading token account=%s provider=%s", account.id, account.provider)
    token, expiry = token_repository.read_access_token(account)
    if token and expiry and expiry > utcnow() + timedelta(seconds=_SAFETY_BUFFER_SECONDS):
        return token

    log.info("token_service: token expired or missing account=%s", account.id)
    return _refresh_with_lock(account)


def _refresh_with_lock(account) -> str:
    lock_key = f"token-refresh:{account.id}"
    owner = uuid.uuid4().hex
    deadline = time.monotonic() + _LOCK_WAIT_TIMEOUT_SECONDS

    while True:
        # Re-check before every acquire attempt, not just after a failed one:
        # by the time the lock frees up, whoever held it may have already
        # persisted a fresh token, and an unconditional acquire attempt here
        # would win the now-free lock and redundantly refresh a second time.
        token, expiry = token_repository.read_access_token(account)
        if token and expiry and expiry > utcnow() + timedelta(seconds=_SAFETY_BUFFER_SECONDS):
            return token

        if token_lock.acquire(lock_key, ttl_seconds=_LOCK_TTL_SECONDS, owner=owner):
            log.info("token_service: acquired refresh lock account=%s", account.id)
            try:
                token = _do_refresh(account)
                log.info("token_service: refresh successful account=%s", account.id)
                return token
            except Exception:
                log.warning("token_service: refresh failed account=%s", account.id)
                raise
            finally:
                token_lock.release(lock_key, owner)

        log.info("token_service: waiting for refresh lock account=%s", account.id)
        if time.monotonic() >= deadline:
            log.warning("token_service: lock wait timed out account=%s", account.id)
            raise UpstreamServiceError(
                "Token refresh timed out. Please try again.",
                provider=account.provider,
            )
        time.sleep(_POLL_INTERVAL_SECONDS)


def _do_refresh(account) -> str:
    account.reload()
    if not account.encrypted_refresh_token:
        raise NotConnectedError("No refresh token stored for this account; reconnect required.")
    refresh_token = crypto.decrypt(account.encrypted_refresh_token)

    if account.provider == MICROSOFT:
        data = _refresh_microsoft(account, refresh_token)
    else:
        data = _refresh_google(account, refresh_token)

    expiry = utcnow() + timedelta(seconds=int(data.get("expires_in", 3600)))
    token_repository.persist_refresh(
        account,
        access_token=data["access_token"],
        refresh_token=data.get("refresh_token"),
        expiry=expiry,
        presented_refresh_token=refresh_token,
    )
    return data["access_token"]


def _mark_revoked(account) -> None:
    from app.models import CONNECTION_REVOKED
    account.connection_status = CONNECTION_REVOKED
    account.save()
    token_repository.clear_access_token(account)


def _refresh_google(account, refresh_token: str) -> dict:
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


def _refresh_microsoft(account, refresh_token: str) -> dict:
    # Imported lazily: core must not depend on a provider package at import time.
    from app.integrations.microsoft import auth as ms_auth

    try:
        return ms_auth.refresh_access_token(refresh_token)
    except NotConnectedError:
        _mark_revoked(account)
        raise
