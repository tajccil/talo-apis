"""Cross-process-safe token refresh: Mongo as the source of truth, a
distributed lock so only one worker ever refreshes a given account at a time,
and a bumped ``token_version`` on every successful refresh.

See ``app/integrations/core/token_service.py`` for why an in-process cache
(the previous design) can't be correct with multiple gunicorn workers.
"""
from __future__ import annotations

import threading
import time
from datetime import timedelta

import pytest

from app.integrations.core import crypto, token_lock, token_repository, token_service
from app.integrations.core.permission_policy import UpstreamServiceError
from app.models import ConnectedAccount
from app.models.token_lock import TokenLock
from app.models.types import utcnow

_SCOPE = "https://graph.microsoft.com/Calendars.Read"


@pytest.fixture()
def ms_account(app, make_user):
    user = make_user()
    account = ConnectedAccount(
        user_id=str(user.id), provider="microsoft", provider_account_id="ms-oid-svc",
        granted_scopes=[_SCOPE, "offline_access"], connection_status="active",
        encrypted_refresh_token=crypto.encrypt("rt-original"),
    )
    account.save()
    return account


def test_unexpired_token_never_calls_refresh(app, ms_account, monkeypatch):
    token_repository.write_access_token(ms_account, "good-token", utcnow() + timedelta(hours=1))

    def boom(_rt):
        raise AssertionError("should not refresh while the stored token is still valid")

    from app.integrations.microsoft import auth as ms_auth
    monkeypatch.setattr(ms_auth, "refresh_access_token", boom)

    assert token_service.get_valid_access_token(ms_account) == "good-token"


def test_refresh_bumps_token_version(app, ms_account, monkeypatch):
    from app.integrations.microsoft import auth as ms_auth
    monkeypatch.setattr(ms_auth, "refresh_access_token",
                        lambda rt: {"access_token": "at-1", "refresh_token": "rt-1", "expires_in": 3600})

    assert ms_account.token_version == 0
    token_service.get_valid_access_token(ms_account)
    ms_account.reload()
    assert ms_account.token_version == 1


def test_concurrent_refresh_only_happens_once(app, ms_account, monkeypatch):
    """Two 'workers' (threads, each with their own freshly-loaded copy of the
    account -- simulating two separate gunicorn processes) both need a refresh
    at the same moment. Only one may actually call the provider; the other
    must wait and read back the winner's fresh token instead of refreshing
    again itself.
    """
    from app.integrations.microsoft import auth as ms_auth

    calls = []
    calls_lock = threading.Lock()

    def slow_refresh(rt):
        with calls_lock:
            calls.append(rt)
        time.sleep(0.3)  # long enough that the other thread is definitely still waiting
        return {"access_token": "at-won", "refresh_token": "rt-won", "expires_in": 3600}

    monkeypatch.setattr(ms_auth, "refresh_access_token", slow_refresh)

    account_id = str(ms_account.id)
    flask_app = app
    results = []

    def worker():
        with flask_app.app_context():
            own_copy = ConnectedAccount.objects(id=account_id).first()
            results.append(token_service.get_valid_access_token(own_copy))

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)

    assert len(calls) == 1, "the provider's refresh endpoint must be hit exactly once"
    assert results == ["at-won", "at-won"]


def test_stale_lock_is_stealable(app, ms_account, monkeypatch):
    """A lock left behind by a crashed/killed worker must not wedge every
    future request for this account forever."""
    from app.integrations.microsoft import auth as ms_auth
    monkeypatch.setattr(ms_auth, "refresh_access_token",
                        lambda rt: {"access_token": "fresh", "expires_in": 3600})

    key = f"token-refresh:{ms_account.id}"
    TokenLock(
        key=key, owner="dead-worker",
        expires_at=utcnow() - timedelta(seconds=1), acquired_at=utcnow() - timedelta(seconds=30),
    ).save()

    assert token_service.get_valid_access_token(ms_account) == "fresh"


def test_live_lock_times_out_rather_than_hanging(app, ms_account, monkeypatch):
    key = f"token-refresh:{ms_account.id}"
    TokenLock(key=key, owner="someone-else", expires_at=utcnow() + timedelta(seconds=60), acquired_at=utcnow()).save()

    monkeypatch.setattr(token_service, "_LOCK_WAIT_TIMEOUT_SECONDS", 0.3)
    monkeypatch.setattr(token_service, "_POLL_INTERVAL_SECONDS", 0.05)

    with pytest.raises(UpstreamServiceError):
        token_service.get_valid_access_token(ms_account)


def test_lock_acquire_release_and_contention(app):
    key = "test-lock-key"
    assert token_lock.acquire(key, ttl_seconds=5, owner="a") is True
    assert token_lock.acquire(key, ttl_seconds=5, owner="b") is False  # "a" still holds it

    token_lock.release(key, "a")
    assert token_lock.acquire(key, ttl_seconds=5, owner="b") is True
    token_lock.release(key, "b")
