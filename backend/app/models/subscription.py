"""A user's billing subscription (US-E7-API-2).

One document per user, mirroring their Stripe customer/subscription. The local
record is the source of truth the app reads for gating decisions (see
``app/billing/billing_service.py``): Stripe webhooks keep ``status`` and
``current_period_end`` in step with Stripe, so no synchronous Stripe call is
needed to answer "is this user subscribed".

The ``status`` mirrors Stripe's subscription statuses we care about. ``"none"``
is the pre-checkout default (no Stripe subscription yet). Removal is a soft
delete (CAT 01). Stripe identifiers are internal and are NEVER returned through
any API response (``to_public_dict`` omits them), mirroring how
``ConnectedAccount`` hides its refresh token.
"""
from __future__ import annotations

from mongoengine import DateTimeField, Document, StringField

from app.models.types import utcnow

STATUS_NONE = "none"
STATUS_TRIALING = "trialing"
STATUS_ACTIVE = "active"
STATUS_CANCELED = "canceled"
STATUS_PAST_DUE = "past_due"

# Statuses that grant paid access (so no nudge / no hard block applies).
ACTIVE_STATUSES = (STATUS_TRIALING, STATUS_ACTIVE)
ALL_STATUSES = (STATUS_NONE, STATUS_TRIALING, STATUS_ACTIVE, STATUS_CANCELED, STATUS_PAST_DUE)


class Subscription(Document):
    meta = {
        "collection": "subscriptions",
        "indexes": [
            "user_id",
            "stripe_customer_id",
        ],
    }

    user_id = StringField(required=True)
    stripe_customer_id = StringField()
    # Nullable until a checkout completes and Stripe creates the subscription.
    stripe_subscription_id = StringField()
    status = StringField(required=True, default=STATUS_NONE, choices=ALL_STATUSES, max_length=20)
    current_period_end = DateTimeField()

    created_at = DateTimeField(default=utcnow)
    updated_at = DateTimeField(default=utcnow)
    deleted_at = DateTimeField()

    def is_active(self) -> bool:
        """Whether this subscription currently grants paid access."""
        return self.status in ACTIVE_STATUSES

    def to_public_dict(self) -> dict:
        """Safe representation. NEVER includes the Stripe customer/subscription
        identifiers (internal billing references)."""
        return {
            "id": str(self.id),
            "status": self.status,
            "current_period_end": self.current_period_end.isoformat()
            if self.current_period_end
            else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
