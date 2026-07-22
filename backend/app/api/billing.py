"""Billing API — day-7 status, Stripe checkout, and the Stripe webhook
(US-E7-API-2).

Three endpoints, thin over ``app/billing/billing_service.py``:

* ``GET  /api/billing/status``   → the day-7 gating booleans (auth required)
* ``POST /api/billing/checkout`` → a Stripe Checkout Session (auth + Idempotency-Key)
* ``POST /api/billing/webhook``  → Stripe → us (NO auth: verified by signature)

The webhook endpoint is deliberately unauthenticated — Stripe calls it directly
and it is secured by ``Stripe-Signature`` verification instead of a session.

Contract guarantees (CAT 15): every response carries ``request_id`` (and the
``X-Request-Id`` header); error bodies are ``{"error","message","request_id"}``.
The paywall flags default off, so ``/status`` never gates a user; and
``/checkout`` returns a controlled ``503`` when Stripe is unconfigured — it never
fabricates a checkout URL.
"""
from __future__ import annotations

import uuid

from flask import Blueprint, g, jsonify, request

from app.auth.session import login_required
from app.billing.billing_service import (
    create_checkout_session,
    get_billing_status,
    handle_webhook_event,
)
from app.billing.stripe_client import (
    InvalidSignatureError,
    StripeNotConfiguredError,
    StripeUpstreamError,
    BillingError,
)

billing_bp = Blueprint("billing", __name__, url_prefix="/api/billing")


def _request_id() -> str:
    return uuid.uuid4().hex


def _ok(payload: dict, request_id: str, status: int = 200):
    resp = jsonify(payload)
    resp.status_code = status
    resp.headers["X-Request-Id"] = request_id
    return resp


def _err(slug: str, message: str, status: int, request_id: str):
    resp = jsonify({"error": slug, "message": message, "request_id": request_id})
    resp.status_code = status
    resp.headers["X-Request-Id"] = request_id
    return resp


def _map_billing_error(exc: BillingError, request_id: str):
    """Billing taxonomy → HTTP. Missing config → 503 (never 500)."""
    if isinstance(exc, StripeNotConfiguredError):
        return _err("stripe_not_configured", str(exc), 503, request_id)
    if isinstance(exc, InvalidSignatureError):
        return _err("invalid_signature", str(exc), 400, request_id)
    if isinstance(exc, StripeUpstreamError):
        return _err("stripe_upstream_error", str(exc), 502, request_id)
    return _err("billing_error", str(exc) or "Billing request failed.", 502, request_id)


@billing_bp.get("/status")
@login_required
def billing_status():
    """Day-7 gating booleans for the signed-in user (flags default off → no gate)."""
    request_id = _request_id()
    return _ok(get_billing_status(g.current_user), request_id)


@billing_bp.post("/checkout")
@login_required
def create_checkout():
    """Create a Stripe Checkout Session. Requires an ``Idempotency-Key`` header."""
    request_id = _request_id()
    idempotency_key = request.headers.get("Idempotency-Key")
    if not idempotency_key or not idempotency_key.strip():
        return _err(
            "missing_idempotency_key",
            "An 'Idempotency-Key' header is required.",
            400,
            request_id,
        )
    try:
        session = create_checkout_session(g.current_user, idempotency_key.strip())
    except BillingError as exc:
        return _map_billing_error(exc, request_id)
    return _ok(session, request_id)


@billing_bp.post("/webhook")
def stripe_webhook():
    """Stripe webhook receiver. Unauthenticated by design — verified by the
    ``Stripe-Signature`` header. Idempotent: a replayed event is a 200 no-op."""
    request_id = _request_id()
    sig_header = request.headers.get("Stripe-Signature", "")
    payload = request.get_data()
    try:
        result = handle_webhook_event(payload, sig_header)
    except BillingError as exc:
        return _map_billing_error(exc, request_id)
    return _ok({"received": True, "duplicate": result.get("duplicate", False)}, request_id)
