"""Billing logic: day-7 paywall computation, checkout, idempotent webhooks
(US-E7-API-2).

This module is the single home for the gating decision and the Stripe
orchestration. Two feature flags — ``PAYWALL_NUDGE_ENABLED`` and
``PAYWALL_HARD_BLOCK_ENABLED`` — both default **False**, so
:func:`get_billing_status` reports ``nudge_due=False`` / ``hard_blocked=False``
for every user until a flag is flipped. Nothing here blocks a request; the API
only *surfaces* the booleans (native enforces them), so enabling a flag can never
retroactively break an existing endpoint.

Stripe I/O goes through the pluggable :class:`~app.billing.stripe_client.StripeClient`
(disabled by default — never fabricates a checkout). Webhook processing is made
idempotent by the :class:`~app.models.webhook_event.WebhookEvent` ledger keyed on
Stripe's unique event id.
"""
from __future__ import annotations

import logging

from flask import current_app
from mongoengine.errors import NotUniqueError

from app.billing.stripe_client import (
    BillingError,
    build_stripe_client,
)
from app.models.subscription import (
    STATUS_ACTIVE,
    STATUS_CANCELED,
    STATUS_NONE,
    Subscription,
)
from app.models.types import utcnow
from app.models.webhook_event import WebhookEvent as WebhookEventLedger

log = logging.getLogger(__name__)

NUDGE_DAY_THRESHOLD = 7

# Stripe event types we act on. Anything else is acknowledged (200) and ignored.
EVENT_CHECKOUT_COMPLETED = "checkout.session.completed"
EVENT_SUBSCRIPTION_UPDATED = "customer.subscription.updated"
EVENT_SUBSCRIPTION_DELETED = "customer.subscription.deleted"


# --- subscription lookup -------------------------------------------------
def _active_subscription(user) -> Subscription | None:
    return (
        Subscription.objects(user_id=str(user.id), deleted_at=None)
        .order_by("-updated_at")
        .first()
    )


# --- day-7 paywall computation ------------------------------------------
def days_since_signup(user) -> int:
    """Whole days between the user's signup (``created_at``) and now.

    MongoEngine/Mongo return naive UTC datetimes; normalise to aware before the
    subtraction so this works against a real database, not just tz-aware inputs."""
    created = user.created_at
    if created is None:
        return 0
    if created.tzinfo is None:
        from datetime import timezone

        created = created.replace(tzinfo=timezone.utc)
    return (utcnow() - created).days


def get_billing_status(user) -> dict:
    """The billing status the native paywall screen reads.

    ``nudge_due`` / ``hard_blocked`` are each ``flag AND day>=7 AND not
    subscribed`` — and both flags default off, so both are ``False`` for every
    user until Lucy enables them. An active/trialing subscription is never gated,
    regardless of day or flags."""
    sub = _active_subscription(user)
    status = sub.status if sub else STATUS_NONE
    is_subscribed = bool(sub and sub.is_active())
    day = days_since_signup(user)

    nudge_flag = bool(current_app.config.get("PAYWALL_NUDGE_ENABLED"))
    hard_flag = bool(current_app.config.get("PAYWALL_HARD_BLOCK_ENABLED"))
    past_threshold = day >= NUDGE_DAY_THRESHOLD and not is_subscribed

    return {
        "day": day,
        "nudge_due": nudge_flag and past_threshold,
        "hard_blocked": hard_flag and past_threshold,
        "subscription_status": status,
    }


# --- checkout ------------------------------------------------------------
def create_checkout_session(user, idempotency_key: str, *, client=None) -> dict:
    """Create a Stripe Checkout Session for this user. ``idempotency_key`` is
    passed to Stripe's native idempotency (a replayed key returns the same
    session). Raises :class:`BillingError` subclasses the route maps to HTTP
    (503 when Stripe is unconfigured — never a fabricated URL)."""
    stripe_client = client if client is not None else build_stripe_client(current_app.config)
    session = stripe_client.create_checkout_session(
        customer_email=user.email,
        client_reference_id=str(user.id),
        idempotency_key=idempotency_key,
    )
    return {"checkout_url": session.checkout_url, "session_id": session.session_id}


# --- webhooks (idempotent) ----------------------------------------------
def _summarize(event) -> str:
    """A tiny, non-sensitive summary for the ledger — never raw payload/secrets."""
    obj_id = event.data.get("id", "") if isinstance(event.data, dict) else ""
    return f"{event.type}:{obj_id}"[:500]


def _apply_event(event) -> None:
    """Apply a verified event to the local Subscription. Best-effort and
    tolerant: an event referencing an unknown user/customer is ignored."""
    data = event.data if isinstance(event.data, dict) else {}

    if event.type == EVENT_CHECKOUT_COMPLETED:
        user_id = data.get("client_reference_id")
        if not user_id:
            return
        sub = Subscription.objects(user_id=str(user_id), deleted_at=None).first()
        if sub is None:
            sub = Subscription(user_id=str(user_id))
        sub.stripe_customer_id = data.get("customer") or sub.stripe_customer_id
        sub.stripe_subscription_id = data.get("subscription") or sub.stripe_subscription_id
        sub.status = STATUS_ACTIVE
        sub.updated_at = utcnow()
        sub.save()
        return

    if event.type in (EVENT_SUBSCRIPTION_UPDATED, EVENT_SUBSCRIPTION_DELETED):
        customer_id = data.get("customer")
        sub = None
        if customer_id:
            sub = Subscription.objects(stripe_customer_id=customer_id, deleted_at=None).first()
        if sub is None:
            return
        if event.type == EVENT_SUBSCRIPTION_DELETED:
            sub.status = STATUS_CANCELED
        else:
            sub.status = data.get("status") or sub.status
        period_end = data.get("current_period_end")
        if isinstance(period_end, (int, float)):
            from datetime import datetime, timezone

            sub.current_period_end = datetime.fromtimestamp(period_end, tz=timezone.utc)
        sub.updated_at = utcnow()
        sub.save()


def handle_webhook_event(payload: bytes, sig_header: str, *, client=None) -> dict:
    """Verify, de-duplicate, and apply a Stripe webhook.

    Idempotent: an event id already in the :class:`WebhookEvent` ledger is a
    no-op (Stripe delivers at-least-once). Raises
    :class:`~app.billing.stripe_client.InvalidSignatureError` (→ 400) on a bad
    signature. Returns ``{"received": True, "duplicate": bool}``."""
    stripe_client = client if client is not None else build_stripe_client(current_app.config)
    event = stripe_client.construct_event(payload, sig_header)  # raises on bad signature

    if WebhookEventLedger.objects(stripe_event_id=event.event_id).first() is not None:
        log.info("billing: webhook %s already processed, no-op", event.event_id)
        return {"received": True, "duplicate": True}

    _apply_event(event)

    try:
        WebhookEventLedger(
            stripe_event_id=event.event_id,
            event_type=event.type,
            payload_summary=_summarize(event),
        ).save()
    except NotUniqueError:
        # A concurrent delivery inserted first — the effect is already applied
        # idempotently; treat as a duplicate rather than an error.
        log.info("billing: webhook %s raced a duplicate insert", event.event_id)
        return {"received": True, "duplicate": True}

    return {"received": True, "duplicate": False}


__all__ = [
    "BillingError",
    "days_since_signup",
    "get_billing_status",
    "create_checkout_session",
    "handle_webhook_event",
]
