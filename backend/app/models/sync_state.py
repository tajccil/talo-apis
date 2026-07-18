"""Per-user, per-resource incremental-sync cursor for the knowledge ingestion
pipeline.

One row per ``(user_id, service_key, resource)`` — e.g. one for Outlook Mail's
inbox messages, one for calendar events. It stores the Microsoft Graph delta
cursor (``@odata.deltaLink`` once a full snapshot completes, or the in-progress
``@odata.nextLink`` / a timestamp watermark for no-delta resources like OneNote)
so each sync tick only fetches what changed since last time — never a full
re-download. This is what makes "detect new/updated/deleted, incrementally" hold
instead of the re-fetch-everything model the assistant is replacing.

The scheduler (Celery Beat dispatcher) reads ``next_run_at`` to decide what's due
and applies per-user jitter so token refreshes don't stampede on a shared tick.
"""
from __future__ import annotations

from mongoengine import DateTimeField, Document, IntField, StringField

from app.models.types import utcnow

# status
STATUS_IDLE = "idle"
STATUS_BACKFILLING = "backfilling"
STATUS_SYNCING = "syncing"
STATUS_ERROR = "error"
STATUS_THROTTLED = "throttled"

# phase
PHASE_BACKFILL = "backfill"  # first full traversal, page-capped per tick
PHASE_DELTA = "delta"  # steady state: follow the persisted deltaLink

# cursor_kind
CURSOR_DELTA = "delta"  # value is an @odata.deltaLink
CURSOR_NEXT = "next"  # value is an in-progress @odata.nextLink (mid-backfill)
CURSOR_TIMESTAMP = "timestamp"  # value is an ISO watermark (no-delta resources)


class SyncState(Document):
    meta = {
        "collection": "sync_states",
        "indexes": [
            {"fields": ["user_id", "service_key", "resource"], "unique": True},
            "next_run_at",
            {"fields": ["status", "next_run_at"]},
        ],
    }

    user_id = StringField(required=True)
    service_key = StringField(required=True)  # connector key, e.g. "outlook_mail"
    resource = StringField(required=True)  # SYNC_SOURCES resource, e.g. "messages"

    cursor = StringField()  # deltaLink | nextLink | ISO watermark
    cursor_kind = StringField(
        choices=(CURSOR_DELTA, CURSOR_NEXT, CURSOR_TIMESTAMP), default=CURSOR_DELTA
    )
    status = StringField(
        choices=(STATUS_IDLE, STATUS_BACKFILLING, STATUS_SYNCING, STATUS_ERROR, STATUS_THROTTLED),
        default=STATUS_IDLE,
    )
    phase = StringField(choices=(PHASE_BACKFILL, PHASE_DELTA), default=PHASE_BACKFILL)

    last_synced_at = DateTimeField()
    next_run_at = DateTimeField()  # when the dispatcher should next enqueue this source
    last_error = StringField()
    error_count = IntField(default=0)

    # cumulative counters (observability)
    items_seen = IntField(default=0)
    items_upserted = IntField(default=0)
    items_removed = IntField(default=0)

    created_at = DateTimeField(default=utcnow)
    updated_at = DateTimeField(default=utcnow)

    def to_public_dict(self) -> dict:
        return {
            "service_key": self.service_key,
            "resource": self.resource,
            "status": self.status,
            "phase": self.phase,
            "last_synced_at": self.last_synced_at.isoformat() if self.last_synced_at else None,
            "next_run_at": self.next_run_at.isoformat() if self.next_run_at else None,
            "items_upserted": self.items_upserted,
            "items_removed": self.items_removed,
            "error_count": self.error_count,
        }
