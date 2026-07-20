"""The Stripe interface and its provider selection (US-E7-API-2).

A :class:`StripeClient` wraps the two Stripe operations this story needs — create
a Checkout Session and verify+parse a webhook event. The design mirrors the E6
voice provider and the E7-API-1 push client: the service layer never imports
``stripe`` directly, so the app boots and the whole test suite runs with NO
Stripe SDK installed and NO credentials, and switching from the disabled default
to real Stripe is a configuration change plus one class.

**Credential state today:** no Stripe test keys exist yet (blocked). So the
default client is :class:`DisabledStripeClient`, whose methods raise
:class:`StripeNotConfiguredError` (mapped to HTTP 503). It NEVER fabricates a
"checkout succeeded" response.

Import-safety: ``import stripe`` is deferred into :class:`RealStripeClient`'s call
paths, never at module load.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Mapping


# --- error taxonomy ------------------------------------------------------
class BillingError(Exception):
    """Base for all billing/Stripe failures. Never leaks upstream internals."""


class StripeNotConfiguredError(BillingError):
    """Stripe credentials/SDK are absent, so the operation cannot run in a
    controlled way. -> HTTP 503. Never a fabricated success."""


class InvalidSignatureError(BillingError):
    """A webhook's ``Stripe-Signature`` failed verification. -> HTTP 400."""


class StripeUpstreamError(BillingError):
    """Stripe was reachable but the call failed (bad request, quota, 5xx).
    -> HTTP 502."""


# --- value objects -------------------------------------------------------
@dataclass(frozen=True)
class CheckoutSession:
    """The result of creating a Checkout Session: what the client needs to
    redirect the user to Stripe-hosted checkout."""

    session_id: str
    checkout_url: str


@dataclass(frozen=True)
class WebhookEvent:
    """A verified, parsed Stripe event reduced to the fields the handler applies.

    ``data`` is the event's ``data.object`` as a plain dict; ``event_id`` and
    ``type`` are the top-level Stripe fields."""

    event_id: str
    type: str
    data: dict


class StripeClient(ABC):
    """A pluggable Stripe backend.

    Implementations MUST be import-safe (defer ``import stripe`` into the call
    path) and MUST translate provider-specific failures into the taxonomy above,
    so the route layer never sees a raw Stripe exception (or returns a 500 for an
    expected condition)."""

    name: str = "base"

    @abstractmethod
    def create_checkout_session(
        self, *, customer_email: str, client_reference_id: str, idempotency_key: str
    ) -> CheckoutSession:
        """Create a Stripe Checkout Session. ``idempotency_key`` is passed to
        Stripe's native idempotency so a replayed request returns the same
        session rather than creating a second one."""

    @abstractmethod
    def construct_event(self, payload: bytes, sig_header: str) -> WebhookEvent:
        """Verify a webhook's signature and parse it. Raise
        :class:`InvalidSignatureError` on a bad/missing signature."""


class DisabledStripeClient(StripeClient):
    """The default client while Stripe is not configured.

    Every operation raises :class:`StripeNotConfiguredError` — an explicit,
    observable 503. It performs no network I/O and never fabricates a session or
    a verified event.
    """

    name = "disabled"

    def create_checkout_session(self, *, customer_email, client_reference_id, idempotency_key):
        raise StripeNotConfiguredError(
            "Stripe is not configured (set STRIPE_SECRET_KEY to enable checkout)."
        )

    def construct_event(self, payload: bytes, sig_header: str):
        raise StripeNotConfiguredError(
            "Stripe is not configured (set STRIPE_WEBHOOK_SECRET to verify webhooks)."
        )


class RealStripeClient(StripeClient):
    """Live Stripe via the ``stripe`` SDK. NOT wired yet — no test keys exist.

    Everything needed is here; going live is: `pip install stripe`, set
    ``STRIPE_SECRET_KEY`` / ``STRIPE_WEBHOOK_SECRET`` / ``STRIPE_PRICE_ID`` /
    success+cancel URLs, and this class is selected automatically. The
    ``import stripe`` stays inside the methods so the app is import-safe without
    the SDK.
    """

    name = "stripe"

    def __init__(self, config: Mapping[str, Any]):
        self._secret_key = config.get("STRIPE_SECRET_KEY", "")
        self._webhook_secret = config.get("STRIPE_WEBHOOK_SECRET", "")
        self._price_id = config.get("STRIPE_PRICE_ID", "")
        self._success_url = config.get("STRIPE_SUCCESS_URL", "")
        self._cancel_url = config.get("STRIPE_CANCEL_URL", "")

    def create_checkout_session(self, *, customer_email, client_reference_id, idempotency_key):
        try:
            import stripe  # deferred: keeps the app import-safe without the SDK
        except ImportError as exc:  # pragma: no cover - only when SDK truly absent
            raise StripeNotConfiguredError("The 'stripe' SDK is not installed.") from exc
        stripe.api_key = self._secret_key
        try:
            session = stripe.checkout.Session.create(
                mode="subscription",
                line_items=[{"price": self._price_id, "quantity": 1}],
                customer_email=customer_email,
                client_reference_id=client_reference_id,
                success_url=self._success_url,
                cancel_url=self._cancel_url,
                idempotency_key=idempotency_key,
            )
        except Exception as exc:  # noqa: BLE001 -- normalise to our taxonomy
            # stripe.error.* subclasses live under the SDK; keep this generic so
            # the module needs no SDK-specific imports at the top level.
            raise StripeUpstreamError(f"Stripe checkout failed: {type(exc).__name__}") from exc
        return CheckoutSession(session_id=session["id"], checkout_url=session["url"])

    def construct_event(self, payload: bytes, sig_header: str):
        try:
            import stripe
        except ImportError as exc:  # pragma: no cover
            raise StripeNotConfiguredError("The 'stripe' SDK is not installed.") from exc
        try:
            event = stripe.Webhook.construct_event(payload, sig_header, self._webhook_secret)
        except Exception as exc:  # noqa: BLE001
            # Signature failures (and malformed payloads) are 400, not 500.
            raise InvalidSignatureError("Webhook signature verification failed.") from exc
        return WebhookEvent(
            event_id=event["id"],
            type=event["type"],
            data=dict(event["data"]["object"]),
        )


def _stripe_configured(config: Mapping[str, Any]) -> bool:
    return bool(config.get("STRIPE_SECRET_KEY"))


def build_stripe_client(
    config: Mapping[str, Any], *, override: StripeClient | None = None
) -> StripeClient:
    """Return the active :class:`StripeClient`.

    ``override`` is the DI seam for tests (a fake client), mirroring
    ``voice_service.build_provider`` / ``build_push_client``. The real client is
    selected only when ``STRIPE_SECRET_KEY`` is present; otherwise the disabled
    client is returned so an unconfigured deployment 503s instead of fabricating
    a checkout."""
    if override is not None:
        return override
    if not _stripe_configured(config):
        return DisabledStripeClient()
    return RealStripeClient(config)
