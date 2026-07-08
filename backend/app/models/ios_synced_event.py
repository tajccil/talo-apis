"""Device calendar events pushed up from iOS EventKit (US-E1-API-6).

iOS has no server-side OAuth calendar, so the native app reads on-device
EventKit and POSTs a snapshot to ``/api/calendar/ios-sync``. The aggregator
(US-E1-API-5) then includes these alongside Google/Microsoft events.

Storage is a full-replace snapshot per sync (not an incremental diff): each
sync soft-deletes the user's prior rows and inserts the new batch. Soft delete
(``deleted_at``) keeps a trail per CAT 01 rather than hard-deleting.
"""
from __future__ import annotations

from mongoengine import DateTimeField, Document, StringField

from app.models.types import utcnow


class IosSyncedEvent(Document):
    meta = {
        "collection": "ios_synced_events",
        "indexes": ["user_id", ("user_id", "deleted_at")],
    }

    user_id = StringField(required=True)
    title = StringField(required=True, max_length=1000)
    # ISO 8601 strings, matching the unified event shape used across providers.
    start_time = StringField(required=True)
    end_time = StringField(required=True)
    location = StringField(max_length=1000)
    created_at = DateTimeField(default=utcnow)
    updated_at = DateTimeField(default=utcnow)
    deleted_at = DateTimeField()  # soft delete; None = live

    def to_unified_dict(self) -> dict:
        """Normalized to the aggregator's canonical event shape."""
        return {
            "id": str(self.id),
            "title": self.title,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "location": self.location,
            "provider": "ios",
        }
