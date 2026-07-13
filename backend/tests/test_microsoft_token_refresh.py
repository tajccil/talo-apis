"""Microsoft token lifecycle through the shared token_manager.

Microsoft rotates refresh tokens: each refresh invalidates the presented token
and returns a replacement. The old code read only ``access_token`` from the
response, so an Outlook connection worked until the first access token expired
and then broke permanently. These tests pin the rotation, the cache, and the
revocation path.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from app.integrations.core import crypto, token_manager
from app.integrations.core.permission_policy import NotConnectedError
from app.models import CONNECTION_REVOKED, ConnectedAccount
from app.models.types import utcnow


@pytest.fixture()
def ms_account(app, make_user):
    user = make_user()
    account = ConnectedAccount(
        user_id=str(user.id),
        provider="microsoft",
        provider_account_id="ms-oid-1",
        granted_scopes=["https://graph.microsoft.com/Calendars.Read", "offline_access"],
        connection_status="active",
        encrypted_refresh_token=crypto.encrypt("rt-original"),
    )
    account.save()
    token_manager._drop_cache(account)
    return account


def test_rotated_refresh_token_is_persisted(app, ms_account, monkeypatch):
    """The whole point: Microsoft hands back a new refresh token and kills the old."""
    from app.integrations.microsoft import auth as ms_auth

    monkeypatch.setattr(ms_auth, "refresh_access_token", lambda rt: {
        "access_token": "at-1", "refresh_token": "rt-rotated", "expires_in": 3600,
    })

    assert token_manager.get_access_token(ms_account) == "at-1"

    ms_account.reload()
    assert crypto.decrypt(ms_account.encrypted_refresh_token) == "rt-rotated"


def test_the_presented_refresh_token_is_the_stored_one(app, ms_account, monkeypatch):
    from app.integrations.microsoft import auth as ms_auth
    seen = {}

    def capture(rt):
        seen["rt"] = rt
        return {"access_token": "at", "refresh_token": "rt-2", "expires_in": 3600}

    monkeypatch.setattr(ms_auth, "refresh_access_token", capture)
    token_manager.get_access_token(ms_account)
    assert seen["rt"] == "rt-original"


def test_two_refreshes_chain_the_rotated_tokens(app, ms_account, monkeypatch):
    """Refresh N+1 must present the token that refresh N returned."""
    from app.integrations.microsoft import auth as ms_auth
    presented = []

    def rotate(rt):
        presented.append(rt)
        return {"access_token": f"at-{len(presented)}",
                "refresh_token": f"rt-{len(presented)}", "expires_in": 3600}

    monkeypatch.setattr(ms_auth, "refresh_access_token", rotate)

    token_manager.get_access_token(ms_account)
    token_manager._drop_cache(ms_account)  # force a second real refresh
    ms_account.reload()
    token_manager.get_access_token(ms_account)

    assert presented == ["rt-original", "rt-1"]


def test_a_response_without_a_refresh_token_keeps_the_stored_one(app, ms_account, monkeypatch):
    """Google omits the key; that must not wipe the stored credential."""
    from app.integrations.microsoft import auth as ms_auth

    monkeypatch.setattr(ms_auth, "refresh_access_token",
                        lambda rt: {"access_token": "at", "expires_in": 3600})
    token_manager.get_access_token(ms_account)

    ms_account.reload()
    assert crypto.decrypt(ms_account.encrypted_refresh_token) == "rt-original"


def test_access_token_is_cached_between_calls(app, ms_account, monkeypatch):
    """Every calendar read used to trigger a full token round-trip to Microsoft."""
    from app.integrations.microsoft import auth as ms_auth
    calls = []

    def counted(rt):
        calls.append(rt)
        return {"access_token": "at", "refresh_token": "rt-x", "expires_in": 3600}

    monkeypatch.setattr(ms_auth, "refresh_access_token", counted)
    token_manager.get_access_token(ms_account)
    token_manager.get_access_token(ms_account)
    token_manager.get_access_token(ms_account)

    assert len(calls) == 1


def test_a_nearly_expired_cached_token_is_refreshed(app, ms_account, monkeypatch):
    """A token stored in Mongo that's within the safety buffer of expiring
    must trigger a real refresh, not be handed back as still-good."""
    from app.integrations.microsoft import auth as ms_auth
    monkeypatch.setattr(ms_auth, "refresh_access_token",
                        lambda rt: {"access_token": "fresh", "expires_in": 3600})

    ms_account.encrypted_access_token = crypto.encrypt("stale")
    ms_account.token_expiry = utcnow() + timedelta(seconds=5)
    ms_account.save()

    assert token_manager.get_access_token(ms_account) == "fresh"


def test_revoked_grant_marks_the_account_and_raises(app, ms_account, monkeypatch):
    """A user revoking access at microsoft.com must yield 'reconnect', not a 500."""
    from app.integrations.microsoft import auth as ms_auth

    def rejected(rt):
        raise NotConnectedError("revoked", provider="microsoft", service="calendar")

    monkeypatch.setattr(ms_auth, "refresh_access_token", rejected)

    with pytest.raises(NotConnectedError):
        token_manager.get_access_token(ms_account)

    ms_account.reload()
    assert ms_account.connection_status == CONNECTION_REVOKED


def test_account_with_no_refresh_token_raises_not_connected(app, ms_account):
    ms_account.encrypted_refresh_token = None
    ms_account.save()
    with pytest.raises(NotConnectedError):
        token_manager.get_access_token(ms_account)


# --- revocation ----------------------------------------------------------
def test_revoking_microsoft_never_posts_to_googles_revoke_endpoint(app, ms_account, monkeypatch):
    """Posting a Microsoft refresh token to accounts.google.com would leak it."""
    def explode(*args, **kwargs):
        raise AssertionError("no HTTP call should be made when revoking Microsoft")

    monkeypatch.setattr(token_manager.requests, "post", explode)
    token_manager.revoke_account(ms_account)

    assert ConnectedAccount.objects(provider="microsoft").count() == 0


def test_revoking_google_still_calls_googles_revoke_endpoint(app, make_user, monkeypatch):
    user = make_user()
    account = ConnectedAccount(
        user_id=str(user.id), provider="google", provider_account_id="g-1",
        granted_scopes=["https://www.googleapis.com/auth/gmail.readonly"],
        connection_status="active", encrypted_refresh_token=crypto.encrypt("g-rt"),
    ).save()
    posted = {}

    def fake_post(url, **kwargs):
        posted["url"] = url
        posted["token"] = kwargs.get("params", {}).get("token")

        class R:
            status_code = 200
        return R()

    monkeypatch.setattr(token_manager.requests, "post", fake_post)
    token_manager.revoke_account(account)

    assert posted["url"] == token_manager.REVOKE_URI
    assert posted["token"] == "g-rt"
