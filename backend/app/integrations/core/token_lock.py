"""A distributed lock over Mongo: only one gunicorn worker may refresh a given
account's token at a time.

Deliberately a two-method contract (``acquire``/``release``) so a Redis-backed
implementation could satisfy it later without any caller changes — nothing
outside this module knows or cares that Mongo is what's backing it today.

Implemented with the raw pymongo driver (not MongoEngine's ``QuerySet``) for
precise control over atomicity: "steal it if the existing lock already
expired, otherwise insert it fresh and let a duplicate-key error mean someone
else holds a live one right now." Both operations are correct under
mongomock (used by the test suite) as well as real MongoDB.
"""
from __future__ import annotations

import logging
from datetime import timedelta

from pymongo.errors import DuplicateKeyError

from app.models.token_lock import TokenLock
from app.models.types import utcnow

log = logging.getLogger(__name__)


def acquire(key: str, *, ttl_seconds: float, owner: str) -> bool:
    """True if ``owner`` now holds the lock for ``key``."""
    now = utcnow()
    expires_at = now + timedelta(seconds=ttl_seconds)
    coll = TokenLock._get_collection()

    stolen = coll.find_one_and_update(
        {"_id": key, "expires_at": {"$lt": now}},
        {"$set": {"owner": owner, "expires_at": expires_at, "acquired_at": now}},
    )
    if stolen is not None:
        log.info("token_lock: stole expired lock key=%s owner=%s", key, owner)
        return True

    try:
        coll.insert_one({"_id": key, "owner": owner, "expires_at": expires_at, "acquired_at": now})
        return True
    except DuplicateKeyError:
        return False


def release(key: str, owner: str) -> None:
    """Only the current owner can release — if this owner's TTL already
    lapsed and someone else stole the lock, that new holder must not have it
    yanked out from under them."""
    TokenLock._get_collection().delete_one({"_id": key, "owner": owner})
