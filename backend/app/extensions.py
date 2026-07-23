"""Flask extension singletons, initialized in the app factory."""
from __future__ import annotations

import logging

import mongoengine
from flask_cors import CORS
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from pymongo.errors import OperationFailure

from app.integrations.vector.qdrant_client import vector_store

log = logging.getLogger(__name__)

# Subject-id fields that must be unique+sparse (password-only users omit them).
_SUBJECT_ID_FIELDS = ("google_subject_id", "microsoft_subject_id", "apple_subject_id")


def reconcile_user_subject_indexes() -> None:
    """Drop stale non-sparse unique subject-id indexes and recreate sparse ones.

    Older DBs created ``google_subject_id_1`` (etc.) as unique but not sparse.
    The User model requires ``sparse=True``. On the first ``User`` query,
    MongoEngine's ``ensure_indexes`` then raises ``IndexKeySpecsConflict``,
    which surfaces as HTTP 500 on ``POST /api/auth/login``.

    After a drop (or if the index is simply missing), recreate the sparse
    unique index here. Do not rely on ``ensure_indexes``: once MongoEngine has
    cached ``User._collection`` in a long-lived Flask process, later drops from
    another process are never repaired.
    """
    from mongoengine.connection import get_db

    col = get_db()["users"]
    try:
        existing = col.index_information()
    except Exception:
        log.warning("could not read users indexes for reconcile", exc_info=True)
        return

    for field in _SUBJECT_ID_FIELDS:
        name = f"{field}_1"
        info = existing.get(name)
        if info and info.get("unique") and not info.get("sparse"):
            try:
                col.drop_index(name)
                log.info("dropped stale non-sparse index %s on users", name)
                existing.pop(name, None)
            except OperationFailure:
                log.warning("failed to drop stale index %s", name, exc_info=True)
                continue
        if name not in existing:
            try:
                col.create_index([(field, 1)], unique=True, sparse=True, name=name)
                log.info("created sparse unique index %s on users", name)
            except OperationFailure:
                log.warning("failed to create sparse index %s", name, exc_info=True)


class _MongoEngine:
    """Thin Flask extension that connects MongoEngine on app init."""

    def init_app(self, app) -> None:
        settings = app.config.get("MONGODB_SETTINGS", {}).copy()
        use_mock = settings.pop("_use_mock", False)
        host = settings.pop("host", "mongodb://localhost:27017/automation_hub")
        db_name = settings.pop("db", None)
        mongoengine.disconnect_all()
        if use_mock:
            import mongomock
            mongoengine.connect(
                host=host, db=db_name, mongo_client_class=mongomock.MongoClient, **settings
            )
        else:
            mongoengine.connect(host=host, db=db_name, **settings)
            reconcile_user_subject_indexes()


db = _MongoEngine()
cors = CORS()
limiter = Limiter(key_func=get_remote_address, default_limits=[])
