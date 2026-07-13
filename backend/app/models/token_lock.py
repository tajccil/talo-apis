"""One row per held (or recently expired) distributed refresh lock.

Just the collection's document shape -- the acquire/release logic (a
steal-if-expired-else-insert-and-catch-duplicate-key pattern) lives in
``app.integrations.core.token_lock``, which talks to this collection mostly
via the raw pymongo driver for precise control over the atomic operations.
"""
from __future__ import annotations

from mongoengine import DateTimeField, Document, StringField


class TokenLock(Document):
    meta = {"collection": "token_locks"}

    key = StringField(primary_key=True)
    owner = StringField(required=True)
    expires_at = DateTimeField(required=True)
    acquired_at = DateTimeField(required=True)
