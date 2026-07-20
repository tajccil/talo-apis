"""A record of one push notification actually sent to a user (US-E7-API-1).

This collection is the **ledger the 2/day cap counts against**. One row is written
by ``app/push/push_service.send_push_if_enabled`` only when a push is genuinely
handed off to the push client successfully — never on a suppressed, disabled, or
failed attempt. The cap is counted per ``(user_id, device_local_date)``, where
``device_local_date`` is the ``YYYY-MM-DD`` of the user's device-local day at send
time (computed from the device's ``timezone_offset_minutes``), NOT the UTC date —
so "2 per day" means 2 per the user's local calendar day and resets at their local
midnight.

Append-only: there is no soft-delete here (it is an audit/rate-limit ledger, not
user-editable content). It joins the GDPR erasure cascade (US-E2-API-3) so a
user's send history is purged on account erasure.
"""
from __future__ import annotations

from mongoengine import DateTimeField, Document, StringField

from app.models.types import utcnow

NOTIFICATION_BRIEF_READY = "brief_ready"
NOTIFICATION_TRAVEL = "travel"
NOTIFICATION_GIFT = "gift"


class PushNotificationLog(Document):
    meta = {
        "collection": "push_notification_logs",
        "indexes": [
            "user_id",
            {"fields": ["user_id", "device_local_date"]},
        ],
    }

    user_id = StringField(required=True)
    notification_type = StringField(required=True, max_length=64)
    sent_at = DateTimeField(default=utcnow)
    # Device-local calendar day (YYYY-MM-DD) the send counted against. This — not
    # the UTC date — is what the 2/day cap groups by.
    device_local_date = StringField(required=True, max_length=10)

    def to_public_dict(self) -> dict:
        return {
            "id": str(self.id),
            "notification_type": self.notification_type,
            "sent_at": self.sent_at.isoformat() if self.sent_at else None,
            "device_local_date": self.device_local_date,
        }
