"""The user's latest known device location (live location tracking).

The browser sends the device position periodically — on a significant move or a
time interval — and we keep the LATEST fix per user so the assistant already
knows where the user is and never has to ask "where are you?".

This is a single, overwritten snapshot, not a history/timeline: there is exactly
one live-location row per user (upserted on each ping). We store only what a
travel planner needs — coordinates, accuracy and freshness — never a track of
past movements. A user clears it by disconnecting location in the client, which
deletes the row.
"""
from __future__ import annotations

from mongoengine import DateTimeField, Document, FloatField, StringField

from app.models.types import utcnow


class UserLocation(Document):
    meta = {
        "collection": "user_locations",
        "indexes": [
            {"fields": ["user_id"], "unique": True},
        ],
    }

    user_id = StringField(required=True, unique=True)
    lat = FloatField(required=True, min_value=-90.0, max_value=90.0)
    lng = FloatField(required=True, min_value=-180.0, max_value=180.0)
    accuracy_m = FloatField(min_value=0.0)  # GPS accuracy radius in metres, if known
    # A reverse-geocoded label cached alongside the fix so we don't geocode on
    # every read (city/address). Refreshed by the location service when stale.
    address = StringField(max_length=1000)
    # IANA timezone the client reported at ping time (e.g. "Europe/London").
    timezone = StringField(max_length=100)
    # When the device captured the fix (client clock, ISO 8601) vs. when we saw it.
    captured_at = DateTimeField()
    created_at = DateTimeField(default=utcnow)
    updated_at = DateTimeField(default=utcnow)

    def to_public_dict(self) -> dict:
        return {
            "lat": self.lat,
            "lng": self.lng,
            "accuracy_m": self.accuracy_m,
            "address": self.address,
            "timezone": self.timezone,
            "captured_at": self.captured_at.isoformat() if self.captured_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
