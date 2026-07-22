"""A registered device that can receive push notifications (US-E7-API-1).

One document per ``(user, push_token)``. A user may have several devices (phone,
tablet); each carries its own ``platform`` (which decides FCM vs APNs later) and
its own ``timezone_offset_minutes`` (which drives the 21:00-07:00 device-local
quiet-hours and the per-device-day 2/day cap — see ``app/push/push_service.py``).

``timezone_offset_minutes`` convention
--------------------------------------
Minutes to **add to UTC** to obtain the device's local wall-clock time — i.e. the
standard ISO/east-positive UTC offset. Examples: ``0`` = UTC, ``60`` =
Europe/London in summer (BST), ``-300`` = America/New_York in winter (EST). So
``device_local = now_utc + timedelta(minutes=timezone_offset_minutes)``. The
native app sends this at registration (talo-native#29).

Removal is a **soft delete** (CAT 01): ``unregister`` stamps ``deleted_at`` and
sets ``enabled=False``; default reads filter ``deleted_at=None``. Re-registering
the same token revives the row rather than creating a duplicate. The stored
``push_token`` is NEVER returned through any API response (``to_public_dict``
omits it), mirroring how ``ConnectedAccount`` hides its refresh token.
"""
from __future__ import annotations

from mongoengine import BooleanField, DateTimeField, Document, IntField, StringField

from app.models.types import utcnow

PLATFORM_IOS = "ios"
PLATFORM_ANDROID = "android"
ALLOWED_PLATFORMS = (PLATFORM_IOS, PLATFORM_ANDROID)


class DeviceToken(Document):
    meta = {
        "collection": "device_tokens",
        "indexes": [
            "user_id",
            "push_token",
            {"fields": ["user_id", "push_token"]},
            {"fields": ["user_id", "deleted_at"]},
        ],
    }

    user_id = StringField(required=True)
    platform = StringField(required=True, choices=ALLOWED_PLATFORMS, max_length=16)
    push_token = StringField(required=True, max_length=512)
    # See the module docstring for the exact sign convention.
    timezone_offset_minutes = IntField(default=0)
    enabled = BooleanField(default=True)

    created_at = DateTimeField(default=utcnow)
    updated_at = DateTimeField(default=utcnow)
    deleted_at = DateTimeField()

    def to_public_dict(self) -> dict:
        """Safe representation. NEVER includes ``push_token`` (Security
        Requirements: never expose a device token, not even the owner's)."""
        return {
            "id": str(self.id),
            "platform": self.platform,
            "enabled": bool(self.enabled),
            "timezone_offset_minutes": self.timezone_offset_minutes,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
