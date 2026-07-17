"""Session-epoch invalidation + backward compatibility (US-E2-API-3 support).

Guards the load-bearing default: a token minted BEFORE the `sepoch` claim
existed (a legacy token) must still authenticate a user whose epoch is the
default 0 — otherwise every active session across the app would 401 on deploy.
"""
from __future__ import annotations

from datetime import timedelta

import jwt
import pytest
from flask import current_app

from app.auth.session import issue_session_token
from app.models.types import utcnow


@pytest.fixture()
def user(make_user):
    return make_user(email="parent@example.com")


def _legacy_token(user) -> str:
    """A token exactly as the app minted them before `sepoch` was added."""
    now = utcnow()
    ttl = int(current_app.config["APP_JWT_TTL_SECONDS"])
    payload = {
        "sub": str(user.id),
        "email": user.email,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl)).timestamp()),
    }
    return jwt.encode(payload, current_app.config["APP_JWT_SECRET"], algorithm="HS256")


def test_legacy_token_without_sepoch_still_authenticates(client, user):
    headers = {"Authorization": f"Bearer {_legacy_token(user)}"}
    assert client.get("/api/profile", headers=headers).status_code == 200


def test_current_token_authenticates(client, user):
    headers = {"Authorization": f"Bearer {issue_session_token(user)}"}
    assert client.get("/api/profile", headers=headers).status_code == 200


def test_stale_epoch_token_is_rejected(client, user):
    # Token minted at the current (0) epoch...
    headers = {"Authorization": f"Bearer {issue_session_token(user)}"}
    assert client.get("/api/profile", headers=headers).status_code == 200
    # ...becomes invalid once the user's epoch is bumped.
    user.session_epoch = 1
    user.save()
    assert client.get("/api/profile", headers=headers).status_code == 401
    # A fresh token at the new epoch works again.
    fresh = {"Authorization": f"Bearer {issue_session_token(user)}"}
    assert client.get("/api/profile", headers=fresh).status_code == 200


def test_legacy_token_rejected_after_bump(client, user):
    user.session_epoch = 2
    user.save()
    # A legacy token (implicit epoch 0) no longer matches a bumped user.
    headers = {"Authorization": f"Bearer {_legacy_token(user)}"}
    assert client.get("/api/profile", headers=headers).status_code == 401
