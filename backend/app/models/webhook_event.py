"""Stripe webhook idempotency ledger (US-E7-API-2).

One row per Stripe event we have already processed, keyed on the **unique**
``stripe_event_id``. This is what makes webhook handling idempotent: on receipt
the handler checks for an existing row and no-ops if found, else processes the
event and inserts the row. Stripe retries webhooks (at-least-once delivery), so
without this ledger a retried ``checkout.session.completed`` could apply twice.

This collection is NOT user-scoped — an event is global infrastructure keyed by
Stripe's event id (a failed-signature event has no user at all), so it does not
join the GDPR erasure cascade. ``payload_summary`` stores only a small, redacted
summary (event type + object id), never the raw payload or any secret — the same
"store redacted summaries, never raw secrets" discipline as
``app/integrations/core/audit_service.py``.
"""
from __future__ import annotations

from mongoengine import DateTimeField, Document, StringField

from app.models.types import utcnow


class WebhookEvent(Document):
    meta = {
        "collection": "webhook_events",
        "indexes": [
            {"fields": ["stripe_event_id"], "unique": True},
            "event_type",
        ],
    }

    # The idempotency key: Stripe's event["id"] (e.g. "evt_..."). Unique so a
    # concurrent duplicate insert fails at the DB level, not just in app logic.
    stripe_event_id = StringField(required=True, unique=True, max_length=255)
    event_type = StringField(required=True, max_length=100)
    processed_at = DateTimeField(default=utcnow)
    # Small, non-sensitive summary only (never the raw event / secrets).
    payload_summary = StringField(max_length=500)

    def to_public_dict(self) -> dict:
        return {
            "id": str(self.id),
            "stripe_event_id": self.stripe_event_id,
            "event_type": self.event_type,
            "processed_at": self.processed_at.isoformat() if self.processed_at else None,
        }
