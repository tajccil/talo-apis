"""Pytest fixtures.

Tests run against an in-memory MongoDB mock (mongomock) and a freshly generated
Fernet key, so no external services or env setup are required. Google API calls
are mocked per test.
"""
from __future__ import annotations

import os
import uuid

import pytest
from cryptography.fernet import Fernet

# A valid Fernet key MUST exist before app.config is imported.
os.environ.setdefault("GOOGLE_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())

from app import create_app  # noqa: E402
from app.auth.session import issue_session_token  # noqa: E402
from app.config import TestConfig  # noqa: E402
from app.integrations.core import crypto  # noqa: E402
from app.models import ConnectedAccount, User  # noqa: E402


class ConftestConfig(TestConfig):
    GOOGLE_MAPS_API_KEY = "test-maps-key"


@pytest.fixture()
def app():
    application = create_app(ConftestConfig)
    with application.app_context():
        yield application
        # Drop all collections to isolate tests
        from mongoengine.connection import get_db
        test_db = get_db()
        for coll_name in test_db.list_collection_names():
            test_db.drop_collection(coll_name)


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def make_user(app):
    def _make(email="user@example.com", sub=None):
        user = User(
            google_subject_id=sub or f"sub-{uuid.uuid4()}",
            email=email,
            display_name="Test User",
        )
        user.save()
        return user

    return _make


@pytest.fixture()
def auth_headers(app):
    def _headers(user):
        return {"Authorization": f"Bearer {issue_session_token(user)}"}

    return _headers


@pytest.fixture()
def connect_account(app):
    def _connect(user, scopes, refresh_token="refresh-token-value"):
        account = ConnectedAccount(
            user_id=str(user.id),
            provider="google",
            provider_account_id=user.google_subject_id,
            granted_scopes=list(scopes),
            connection_status="active",
            encrypted_refresh_token=crypto.encrypt(refresh_token),
        )
        account.save()
        return account

    return _connect
