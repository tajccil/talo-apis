"""Billing + day-7 paywall (US-E7-API-2).

Stripe-backed subscription infrastructure with two feature flags
(``PAYWALL_NUDGE_ENABLED`` / ``PAYWALL_HARD_BLOCK_ENABLED``, both default off).
The mechanism is built end-to-end but gates nobody until a flag is flipped.
Stripe calls sit behind a pluggable :class:`~app.billing.stripe_client.StripeClient`
that ships disabled (no credentials) and never fabricates a checkout.
"""
