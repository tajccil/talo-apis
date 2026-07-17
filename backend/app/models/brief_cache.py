"""Per-user/day cache for the Daily Brief's expensive enrichments (US-E3-API-2).

Weather (a live Weather API call) and travel (a Routes API call) are the slow
part of the brief; without caching, two brief loads in a day both pay the full
round trip and blow the "<800ms P95" NFR. This stores each successful lookup
keyed by ``(user_id, kind, cache_key)`` with an explicit ``expires_at``.

Freshness is enforced in code (``cache_get`` ignores expired rows), so it is
correct even where the Mongo TTL index hasn't garbage-collected yet (and under
mongomock, which doesn't run TTL expiry at all). The TTL index is just cleanup.

Every helper is best-effort: any DB hiccup degrades to a cache MISS (re-fetch),
never an error — the brief must never fail because caching did.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from mongoengine import DateTimeField, DictField, Document, StringField

from app.models.types import utcnow

CACHE_WEATHER = "weather"
CACHE_TRAVEL = "travel"


class BriefCache(Document):
    meta = {
        "collection": "brief_cache",
        "indexes": [
            {"fields": ["user_id", "kind", "cache_key"], "unique": True},
            # TTL cleanup only; correctness comes from the expires_at check below.
            {"fields": ["expires_at"], "expireAfterSeconds": 0},
        ],
    }

    user_id = StringField(required=True)
    kind = StringField(required=True, choices=(CACHE_WEATHER, CACHE_TRAVEL))
    cache_key = StringField(required=True)
    payload = DictField(required=True)
    created_at = DateTimeField(default=utcnow)
    expires_at = DateTimeField(required=True)


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def cache_get(user_id: str, kind: str, cache_key: str) -> dict | None:
    """A still-fresh cached payload, or None (miss/expired/error)."""
    try:
        row = BriefCache.objects(user_id=user_id, kind=kind, cache_key=cache_key).first()
    except Exception:  # noqa: BLE001 - cache miss on any DB error
        return None
    if row is None:
        return None
    exp = _aware(row.expires_at)
    if exp is not None and exp <= datetime.now(timezone.utc):
        return None  # stale — treat as a miss so the caller re-fetches
    return row.payload or None


def cache_set(user_id: str, kind: str, cache_key: str, payload: dict, ttl_seconds: int) -> None:
    """Write-through a successful lookup. Best-effort; never raises."""
    if not payload or ttl_seconds <= 0:
        return
    try:
        now = utcnow()
        BriefCache.objects(user_id=user_id, kind=kind, cache_key=cache_key).update_one(
            set__payload=payload,
            set__created_at=now,
            set__expires_at=now + timedelta(seconds=ttl_seconds),
            upsert=True,
        )
    except Exception:  # noqa: BLE001 - a failed cache write must not break the brief
        pass
