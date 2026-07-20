"""US-E7-API-2 — Stripe billing and day-7 paywall flags.

Covers the three endpoints (status/checkout/webhook), the day-7 gating logic with
both flags defaulting OFF, Stripe checkout idempotency, idempotent webhook
handling, the Stripe-not-configured 503 (never a fabricated checkout), validation,
model serialization, wiring, and erasure.

A fake StripeClient is injected everywhere — no real Stripe call is ever made.
"""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

import app.billing.billing_service as billing_service
from app.billing.stripe_client import (
    CheckoutSession,
    InvalidSignatureError,
    StripeUpstreamError,
    WebhookEvent as StripeEvent,
)
from app.models.subscription import STATUS_ACTIVE, STATUS_CANCELED, Subscription
from app.models.types import utcnow
from app.models.webhook_event import WebhookEvent


# --- fakes ---------------------------------------------------------------
class FakeStripeClient:
    """Records calls; idempotent by key (mirrors Stripe's native idempotency)."""

    def __init__(self, event=None, raise_on_construct=None, raise_on_checkout=None):
        self.event = event
        self.raise_on_construct = raise_on_construct
        self.raise_on_checkout = raise_on_checkout
        self.sessions_by_key: dict[str, CheckoutSession] = {}
        self.create_calls = 0
        self.construct_calls = 0

    def create_checkout_session(self, *, customer_email, client_reference_id, idempotency_key):
        if self.raise_on_checkout:
            raise self.raise_on_checkout
        if idempotency_key in self.sessions_by_key:
            return self.sessions_by_key[idempotency_key]  # same key -> same session
        self.create_calls += 1
        sess = CheckoutSession(
            session_id=f"cs_test_{self.create_calls}",
            checkout_url=f"https://checkout.stripe.com/c/pay/cs_test_{self.create_calls}",
        )
        self.sessions_by_key[idempotency_key] = sess
        return sess

    def construct_event(self, payload, sig_header):
        self.construct_calls += 1
        if self.raise_on_construct:
            raise self.raise_on_construct
        return self.event


def _use_client(monkeypatch, fake):
    monkeypatch.setattr(billing_service, "build_stripe_client", lambda config, override=None: fake)


def _event(event_type, data, event_id="evt_test_1"):
    return StripeEvent(event_id=event_id, type=event_type, data=data)


def _backdate(user, days):
    user.created_at = utcnow() - timedelta(days=days)
    user.save()
    return user


# --- status: auth + defaults --------------------------------------------
def test_status_requires_auth(client):
    assert client.get("/api/billing/status").status_code == 401


def test_status_defaults_to_no_gate(client, make_user, auth_headers):
    user = make_user()
    r = client.get("/api/billing/status", headers=auth_headers(user))
    assert r.status_code == 200
    body = r.get_json()
    assert body["nudge_due"] is False
    assert body["hard_blocked"] is False
    assert body["subscription_status"] == "none"
    assert body["day"] == 0
    assert r.headers.get("X-Request-Id")


def test_paywall_flags_default_false(app):
    assert app.config["PAYWALL_NUDGE_ENABLED"] is False
    assert app.config["PAYWALL_HARD_BLOCK_ENABLED"] is False


def test_status_no_gate_after_day7_when_flags_off(client, make_user, auth_headers):
    """Flags OFF is the shipped default: even an 8-day-old, unsubscribed user is not gated."""
    user = _backdate(make_user(), 8)
    body = client.get("/api/billing/status", headers=auth_headers(user)).get_json()
    assert body["day"] >= 7
    assert body["nudge_due"] is False
    assert body["hard_blocked"] is False


def test_status_nudge_due_after_day7_when_flag_on(app, client, make_user, auth_headers):
    app.config["PAYWALL_NUDGE_ENABLED"] = True
    user = _backdate(make_user(), 8)
    body = client.get("/api/billing/status", headers=auth_headers(user)).get_json()
    assert body["nudge_due"] is True
    assert body["hard_blocked"] is False  # hard flag still off


def test_status_hard_block_when_flag_on(app, client, make_user, auth_headers):
    app.config["PAYWALL_HARD_BLOCK_ENABLED"] = True
    user = _backdate(make_user(), 10)
    body = client.get("/api/billing/status", headers=auth_headers(user)).get_json()
    assert body["hard_blocked"] is True


@pytest.mark.parametrize("days,expected", [(6, False), (7, True), (8, True)])
def test_status_day7_boundary(app, client, make_user, auth_headers, days, expected):
    app.config["PAYWALL_NUDGE_ENABLED"] = True
    user = _backdate(make_user(), days)
    body = client.get("/api/billing/status", headers=auth_headers(user)).get_json()
    assert body["nudge_due"] is expected


def test_status_no_gate_when_subscription_active(app, client, make_user, auth_headers):
    app.config["PAYWALL_NUDGE_ENABLED"] = True
    app.config["PAYWALL_HARD_BLOCK_ENABLED"] = True
    user = _backdate(make_user(), 30)
    Subscription(user_id=str(user.id), status=STATUS_ACTIVE).save()
    body = client.get("/api/billing/status", headers=auth_headers(user)).get_json()
    assert body["subscription_status"] == "active"
    assert body["nudge_due"] is False
    assert body["hard_blocked"] is False


def test_status_canceled_subscription_is_gated_when_flag_on(app, client, make_user, auth_headers):
    app.config["PAYWALL_NUDGE_ENABLED"] = True
    user = _backdate(make_user(), 9)
    Subscription(user_id=str(user.id), status=STATUS_CANCELED).save()
    body = client.get("/api/billing/status", headers=auth_headers(user)).get_json()
    assert body["nudge_due"] is True  # canceled is not active


def test_days_since_signup(make_user):
    user = _backdate(make_user(), 5)
    assert billing_service.days_since_signup(user) == 5


# --- checkout ------------------------------------------------------------
def test_checkout_requires_auth(client):
    assert client.post("/api/billing/checkout", headers={"Idempotency-Key": "k"}).status_code == 401


def test_checkout_requires_idempotency_key(client, make_user, auth_headers):
    r = client.post("/api/billing/checkout", headers=auth_headers(user=make_user()))
    assert r.status_code == 400
    assert r.get_json()["error"] == "missing_idempotency_key"
    assert r.get_json()["request_id"]


def test_checkout_503_when_stripe_unconfigured(client, make_user, auth_headers):
    """Default config has no STRIPE_SECRET_KEY -> DisabledStripeClient -> 503, never a fake URL."""
    h = {**auth_headers(make_user()), "Idempotency-Key": "key-1"}
    r = client.post("/api/billing/checkout", headers=h)
    assert r.status_code == 503
    assert r.get_json()["error"] == "stripe_not_configured"
    assert "checkout_url" not in r.get_json()


def test_checkout_returns_session(client, make_user, auth_headers, monkeypatch):
    fake = FakeStripeClient()
    _use_client(monkeypatch, fake)
    h = {**auth_headers(make_user()), "Idempotency-Key": "key-1"}
    r = client.post("/api/billing/checkout", headers=h)
    assert r.status_code == 200
    body = r.get_json()
    assert body["session_id"] == "cs_test_1"
    assert body["checkout_url"].startswith("https://checkout.stripe.com/")


def test_checkout_same_idempotency_key_returns_same_session(client, make_user, auth_headers, monkeypatch):
    fake = FakeStripeClient()
    _use_client(monkeypatch, fake)
    h = {**auth_headers(make_user()), "Idempotency-Key": "same-key"}
    r1 = client.post("/api/billing/checkout", headers=h)
    r2 = client.post("/api/billing/checkout", headers=h)
    assert r1.get_json() == r2.get_json()
    assert fake.create_calls == 1  # only one real session created


def test_checkout_different_keys_create_different_sessions(client, make_user, auth_headers, monkeypatch):
    fake = FakeStripeClient()
    _use_client(monkeypatch, fake)
    user = make_user()
    r1 = client.post("/api/billing/checkout", headers={**auth_headers(user), "Idempotency-Key": "k1"})
    r2 = client.post("/api/billing/checkout", headers={**auth_headers(user), "Idempotency-Key": "k2"})
    assert r1.get_json()["session_id"] != r2.get_json()["session_id"]
    assert fake.create_calls == 2


def test_checkout_upstream_error_maps_502(client, make_user, auth_headers, monkeypatch):
    fake = FakeStripeClient(raise_on_checkout=StripeUpstreamError("boom"))
    _use_client(monkeypatch, fake)
    h = {**auth_headers(make_user()), "Idempotency-Key": "k"}
    r = client.post("/api/billing/checkout", headers=h)
    assert r.status_code == 502
    assert r.get_json()["error"] == "stripe_upstream_error"


# --- webhook -------------------------------------------------------------
def test_webhook_rejects_invalid_signature(client, monkeypatch):
    fake = FakeStripeClient(raise_on_construct=InvalidSignatureError("bad sig"))
    _use_client(monkeypatch, fake)
    r = client.post("/api/billing/webhook", data=b"{}", headers={"Stripe-Signature": "bad"})
    assert r.status_code == 400
    assert r.get_json()["error"] == "invalid_signature"
    assert r.get_json()["request_id"]


def test_webhook_503_when_unconfigured(client):
    """No webhook secret -> DisabledStripeClient.construct_event raises -> 503."""
    r = client.post("/api/billing/webhook", data=b"{}", headers={"Stripe-Signature": "x"})
    assert r.status_code == 503
    assert r.get_json()["error"] == "stripe_not_configured"


def test_webhook_activates_subscription_on_checkout_completed(client, make_user, monkeypatch):
    user = make_user()
    ev = _event("checkout.session.completed", {
        "id": "cs_test_1", "client_reference_id": str(user.id),
        "customer": "cus_1", "subscription": "sub_1",
    })
    _use_client(monkeypatch, FakeStripeClient(event=ev))
    r = client.post("/api/billing/webhook", data=b"{}", headers={"Stripe-Signature": "ok"})
    assert r.status_code == 200
    assert r.get_json()["received"] is True
    sub = Subscription.objects(user_id=str(user.id)).first()
    assert sub is not None
    assert sub.status == STATUS_ACTIVE
    assert sub.stripe_customer_id == "cus_1"
    assert WebhookEvent.objects(stripe_event_id="evt_test_1").count() == 1


def test_webhook_is_idempotent_on_replay(client, make_user, monkeypatch):
    user = make_user()
    ev = _event("checkout.session.completed", {
        "id": "cs_test_1", "client_reference_id": str(user.id), "customer": "cus_1",
    }, event_id="evt_replay")
    fake = FakeStripeClient(event=ev)
    _use_client(monkeypatch, fake)
    r1 = client.post("/api/billing/webhook", data=b"{}", headers={"Stripe-Signature": "ok"})
    r2 = client.post("/api/billing/webhook", data=b"{}", headers={"Stripe-Signature": "ok"})
    assert r1.status_code == 200 and r2.status_code == 200
    assert r2.get_json()["duplicate"] is True
    assert WebhookEvent.objects(stripe_event_id="evt_replay").count() == 1
    assert Subscription.objects(user_id=str(user.id)).count() == 1


def test_webhook_subscription_updated(client, make_user, monkeypatch):
    user = make_user()
    Subscription(user_id=str(user.id), stripe_customer_id="cus_9", status=STATUS_ACTIVE).save()
    ev = _event("customer.subscription.updated", {"id": "sub_9", "customer": "cus_9", "status": "past_due"})
    _use_client(monkeypatch, FakeStripeClient(event=ev))
    client.post("/api/billing/webhook", data=b"{}", headers={"Stripe-Signature": "ok"})
    assert Subscription.objects(user_id=str(user.id)).first().status == "past_due"


def test_webhook_subscription_deleted(client, make_user, monkeypatch):
    user = make_user()
    Subscription(user_id=str(user.id), stripe_customer_id="cus_x", status=STATUS_ACTIVE).save()
    ev = _event("customer.subscription.deleted", {"id": "sub_x", "customer": "cus_x"})
    _use_client(monkeypatch, FakeStripeClient(event=ev))
    client.post("/api/billing/webhook", data=b"{}", headers={"Stripe-Signature": "ok"})
    assert Subscription.objects(user_id=str(user.id)).first().status == STATUS_CANCELED


def test_webhook_unknown_event_type_acknowledged(client, make_user, monkeypatch):
    ev = _event("invoice.paid", {"id": "in_1"})
    _use_client(monkeypatch, FakeStripeClient(event=ev))
    r = client.post("/api/billing/webhook", data=b"{}", headers={"Stripe-Signature": "ok"})
    assert r.status_code == 200  # acknowledged + ledgered, no crash
    assert WebhookEvent.objects(stripe_event_id="evt_test_1").count() == 1


def test_webhook_completed_without_user_ref_ignored(client, monkeypatch):
    ev = _event("checkout.session.completed", {"id": "cs_1"})  # no client_reference_id
    _use_client(monkeypatch, FakeStripeClient(event=ev))
    r = client.post("/api/billing/webhook", data=b"{}", headers={"Stripe-Signature": "ok"})
    assert r.status_code == 200
    assert Subscription.objects.count() == 0


# --- models --------------------------------------------------------------
def test_subscription_to_public_dict_omits_stripe_ids(make_user):
    user = make_user()
    sub = Subscription(user_id=str(user.id), stripe_customer_id="cus_secret",
                       stripe_subscription_id="sub_secret", status=STATUS_ACTIVE).save()
    pub = sub.to_public_dict()
    assert "stripe_customer_id" not in pub
    assert "stripe_subscription_id" not in pub
    assert pub["status"] == "active"


def test_subscription_declares_indexes():
    idx = Subscription._meta["indexes"]
    assert "user_id" in idx
    assert "stripe_customer_id" in idx


def test_webhook_event_declares_unique_index():
    idx = WebhookEvent._meta["indexes"]
    assert {"fields": ["stripe_event_id"], "unique": True} in idx


# --- wiring: blueprint + OpenAPI ----------------------------------------
def test_billing_routes_registered(app):
    rules = {str(r) for r in app.url_map.iter_rules()}
    assert {"/api/billing/status", "/api/billing/checkout", "/api/billing/webhook"} <= rules


def test_openapi_documents_billing_routes_and_tag(app):
    with app.test_request_context():
        from app.api.docs import build_spec
        spec = build_spec()
    for path in ("/api/billing/status", "/api/billing/checkout", "/api/billing/webhook"):
        assert path in spec["paths"]
    # status + checkout are secured; webhook is NOT (Stripe calls it, signature-verified).
    assert "security" in spec["paths"]["/api/billing/status"]["get"]
    assert "security" in spec["paths"]["/api/billing/checkout"]["post"]
    assert "security" not in spec["paths"]["/api/billing/webhook"]["post"]
    billing_tag = next(t for t in spec["tags"] if t["name"] == "billing")
    assert billing_tag["description"]


# --- erasure -------------------------------------------------------------
def test_erasure_purges_subscription_not_webhook_ledger(app, make_user):
    from app.services.erasure_service import erase_user_data
    user = make_user()
    Subscription(user_id=str(user.id), stripe_customer_id="cus_1", status=STATUS_ACTIVE).save()
    WebhookEvent(stripe_event_id="evt_global", event_type="checkout.session.completed").save()
    erase_user_data(user)
    assert Subscription.objects(user_id=str(user.id)).count() == 0  # user PII purged
    assert WebhookEvent.objects(stripe_event_id="evt_global").count() == 1  # global ledger kept
