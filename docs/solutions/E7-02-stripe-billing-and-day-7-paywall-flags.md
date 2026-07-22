# US-E7-API-2 · Stripe billing and day-7 paywall flags

> **Ticket:** [E7-02](../epics/E7-02-stripe-billing-and-day-7-paywall-flags.md) · GitLab [#33](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/33)
> **Epic:** E7 — Notifications and Paywall · **Branch:** `feature/33-us-e7-api-2-stripe-billing-and-day-7-paywall-flags`
> **Completed:** 2026-07-20 · **Status:** ✅ Done (Stripe delivery shipped disabled — see Known limitations)

Stripe-backed subscription infrastructure plus a **day-7 paywall** behind two
feature flags. Built **future-ready** but **P2 / lower-confidence**: both flags
default **`False`**, so the mechanism gates **nobody** (including the UAT cohort)
until the product owner flips a flag. Stripe I/O sits behind a pluggable
`StripeClient` that ships disabled (no credentials) and **never fabricates a
checkout**. Going live is a config change plus one class — the same pattern as
E6 voice and E7-API-1 push.

- **Scope:** backend only (API-2). No paywall UI (native), no pricing UI, no
  dunning/proration.
- **Zero-regression by design:** all new files except pre-approved additive wiring;
  no request-blocking middleware is added to any existing route — "hard block" is
  only a boolean the native app reads, so enabling a flag can never break an
  existing endpoint.

---

## 1. Architecture

```
native app / Stripe
   │  GET /status | POST /checkout        (auth)      POST /webhook (NO auth: signature)
   ▼
app/api/billing.py         ← blueprint: @login_required (status/checkout only),
   │                          request_id, BillingError → HTTP. No logic.
   ▼
app/billing/billing_service.py  ← day-7 computation + checkout + idempotent webhook
   ├─ models/subscription.py     (Subscription — local mirror of Stripe state)
   ├─ models/webhook_event.py    (WebhookEvent — idempotency ledger, unique event id)
   └─ app/billing/stripe_client.py  ← StripeClient ABC
          ├─ DisabledStripeClient  (default: raises StripeNotConfiguredError → 503)
          └─ RealStripeClient      (defers `import stripe`; wired when creds land)
   reuses: auth/session.login_required + g.current_user
```

### Request flow
`login_required` (status/checkout) → route mints `request_id` → service → `_ok`
with `X-Request-Id`. `BillingError` subclasses map to HTTP (503/400/502).

### Day-7 / paywall flow
`get_billing_status` returns `{day, nudge_due, hard_blocked, subscription_status}`.
`day = (utcnow() - user.created_at).days` (tz-normalised — Mongo returns naive UTC).
`nudge_due = PAYWALL_NUDGE_ENABLED and day>=7 and not subscribed`;
`hard_blocked = PAYWALL_HARD_BLOCK_ENABLED and <same>`. Both flags default off ⇒
both fields `False` for everyone. An active/trialing subscription is never gated.

### Checkout flow
`POST /checkout` requires an `Idempotency-Key` header (400 if absent). The key is
passed straight to Stripe's native idempotency, so a replay returns the **same**
session — no duplicate. With no Stripe credentials the disabled client raises
`StripeNotConfiguredError` → **503** (never a fabricated URL).

### Webhook flow (idempotent)
`POST /webhook` is **unauthenticated** — verified by `Stripe-Signature` via
`construct_event` (bad signature → 400). Idempotency: the event id is looked up in
the `WebhookEvent` ledger; if present → 200 no-op; else the event is applied to the
local `Subscription` and a ledger row is inserted (unique index guards concurrent
duplicates). Handles `checkout.session.completed` (→ active),
`customer.subscription.updated` (→ status/period), `customer.subscription.deleted`
(→ canceled). Unknown types are acknowledged (200) and ignored.

### Error / timeout flow
`StripeNotConfiguredError`→503, `InvalidSignatureError`→400, `StripeUpstreamError`→502,
any other `BillingError`→502. The real client wraps Stripe exceptions into this
taxonomy so the route never returns a 500 for an expected condition.

### Stripe-disabled flow
`build_stripe_client` returns `DisabledStripeClient` whenever `STRIPE_SECRET_KEY` is
absent. Its methods raise `StripeNotConfiguredError` — an explicit 503, never a
fabricated session or verified event.

### Future Stripe flow
`pip install stripe`, set `STRIPE_SECRET_KEY` / `STRIPE_WEBHOOK_SECRET` /
`STRIPE_PRICE_ID` / success+cancel URLs → `RealStripeClient` is selected
automatically. Routes, service, models, tests unchanged.

---

## 2. Design decisions
- **Pluggable client, import-safe** — `import stripe` is deferred into the real
  client's methods; the app boots and the whole suite runs with no SDK and no keys.
- **Never fabricate a checkout** — disabled → 503, mirroring API-1's disabled push.
- **Idempotency in two layers** — checkout via Stripe's native `idempotency_key`;
  webhooks via a local `WebhookEvent` ledger keyed on the unique Stripe event id.
- **No server-side gating** — the API only surfaces `nudge_due`/`hard_blocked`;
  native enforces them, so a flag flip can never break an existing endpoint.
- **Local Subscription is the read model** — webhooks keep it in step with Stripe,
  so status checks need no synchronous Stripe call.
- **Stripe IDs are internal** — `to_public_dict()` omits customer/subscription ids.

---

## 3. Data flow / models
**`Subscription`** (`subscriptions`) — user_id, stripe_customer_id,
stripe_subscription_id, status (`none`/`trialing`/`active`/`canceled`/`past_due`),
current_period_end, soft-delete. Indexes: `user_id`, `stripe_customer_id`.
`to_public_dict()` → `{id, status, current_period_end, updated_at}` (no Stripe ids).

**`WebhookEvent`** (`webhook_events`) — **unique** stripe_event_id, event_type,
processed_at, redacted `payload_summary` (`"<type>:<object-id>"`, never raw/secret).
Global (not user-scoped) → not in the erasure cascade.

---

## 4. Endpoints
| Method | Path | Auth | Success |
|---|---|---|---|
| GET | `/api/billing/status` | Yes | `200 {day, nudge_due, hard_blocked, subscription_status}` |
| POST | `/api/billing/checkout` | Yes (+ `Idempotency-Key` header) | `200 {checkout_url, session_id}` |
| POST | `/api/billing/webhook` | **No** (Stripe-Signature) | `200 {received, duplicate}` |

Full tables in `API_DOCUMENTATION.md` → *Billing & day-7 paywall*; auto-published to OpenAPI.

---

## 5. Configuration (`app/config.py`, documented in `backend/.env.example`)
| Var | Default | Purpose |
|---|---|---|
| `PAYWALL_NUDGE_ENABLED` | `false` | Enable the day-7 nudge signal. |
| `PAYWALL_HARD_BLOCK_ENABLED` | `false` | Enable the day-7 hard-block signal. |
| `STRIPE_SECRET_KEY` | `""` | Stripe API key (selects the real client). |
| `STRIPE_WEBHOOK_SECRET` | `""` | Webhook signature secret. |
| `STRIPE_PRICE_ID` | `""` | The subscription price to check out. |
| `STRIPE_SUCCESS_URL` / `STRIPE_CANCEL_URL` | `FRONTEND_URL/billing/{success,cancel}` | Checkout return URLs. |

---

## 6. Validation & error codes
| Condition | Result |
|---|---|
| `Idempotency-Key` missing/blank | `400 missing_idempotency_key` |
| bad/missing `Stripe-Signature` | `400 invalid_signature` |
| no Stripe credentials (checkout/webhook) | `503 stripe_not_configured` |
| Stripe reachable but call failed | `502 stripe_upstream_error` |
| no/expired session (status/checkout) | `401 unauthorized` |

---

## 7. Edge cases handled
Flags off → no gate (every user) · day 6/7/8 boundary · active/trialing → never gated ·
canceled/past_due → gated when flag on · duplicate checkout (same key) → one session ·
different keys → different sessions · webhook replay → applied once, ledger has one row ·
unknown event type → acknowledged, ignored · completed event without user ref → ignored ·
subscription updated/deleted → status synced · Stripe unconfigured → 503, no fake ·
Stripe upstream error → 502 · concurrent duplicate webhook → unique-index dedup.

---

## 8. Acceptance criteria — result
- [x] **Day-7 nudge if `PAYWALL_NUDGE_ENABLED`** → `get_billing_status`; `test_status_nudge_due_after_day7_when_flag_on` + live smoke (day 8 → nudge_due true).
- [x] **Hard flag enabled → block** → `hard_blocked` field; `test_status_hard_block_when_flag_on` + live smoke.
- [x] **Stripe test checkout E2E** → `RealStripeClient.create_checkout_session` (verified via injected fake; real keys pending).
- [x] **Toggles OFF in UAT → no gate** → both flags default `False`; `test_status_defaults_to_no_gate`, `test_paywall_flags_default_false` + live smoke.
- [x] **`Idempotency-Key` → duplicate returns same response** → `test_checkout_same_idempotency_key_returns_same_session`; missing → 400.
- [x] **Webhook idempotent** → `WebhookEvent` ledger; `test_webhook_is_idempotent_on_replay`.
- [x] **Flags unset → default `False`** → `_bool(name, False)`.
- [x] **Billing/webhook errors → structured JSON + `request_id`** → `_err` + `X-Request-Id`.

---

## 9. Testing strategy
`backend/tests/test_billing_api.py` (33 tests): status auth/defaults/flags/day-boundary/
active-vs-canceled, checkout auth/missing-key/503/session/idempotency/upstream-error,
webhook invalid-signature/503/activate/replay/updated/deleted/unknown/no-user,
model serialization + indexes (incl. unique event id), blueprint + OpenAPI wiring
(webhook unsecured), erasure (Subscription purged, global ledger kept). A
`FakeStripeClient` injects outcomes; no real Stripe is ever contacted.

```
tests/test_billing_api.py .................................. 33 passed
full suite: 1617 passed, 1 skipped (no regressions)
```

---

## 10. Manual verification (real MongoDB + real HTTP)
Flags off: status → `200 {day:0, nudge_due:false, hard_blocked:false, none}` · no-auth → 401 ·
checkout missing key → 400 · checkout w/ key, no creds → **503 stripe_not_configured (no URL)** ·
webhook no creds → 503. Flags on + user backdated 8 days → `{day:8, nudge_due:true, hard_blocked:true}`.
OpenAPI: 3 routes present, webhook unsecured, billing tag described.

---

## 11. Known limitations
- **Stripe delivery is disabled at ship** (no test keys). Checkout returns 503; the
  real checkout/webhook signature paths are exercised via an injected fake, not live
  Stripe. Live E2E (`cs_test_...` + Stripe CLI webhook replay) is verified once keys land.
- **`stripe` SDK not in `requirements.txt`** (deferred import, consistent with API-1's
  FCM handling) — `pip install stripe` is the one-line step at go-live.
- **No server-side enforcement** of `hard_blocked` — the API surfaces the boolean;
  native enforces it. A future server-side guard would be additive.

---

## 12. Rollback plan
- **Instant, no deploy:** both flags are already off. If a live paywall misbehaves,
  set `PAYWALL_NUDGE_ENABLED=false` / `PAYWALL_HARD_BLOCK_ENABLED=false` (Rollback
  Plan's named flags) → no gating. Clear Stripe keys → checkout reverts to 503.
- **Full revert:** additive change; reverting the branch removes the billing package/
  blueprint/models and the pre-approved wiring lines with no data migration.

---

## 13. Deployment checklist
- [ ] Deploy with both paywall flags `false` and no Stripe keys (defaults) — no gate, checkout 503.
- [ ] Native app (talo-native#30) reads `GET /api/billing/status`.
- [ ] Mongo indexes auto-created on first write (`subscriptions`, `webhook_events`).
- [ ] Go-live: `pip install stripe`, set keys + price + URLs, register the webhook endpoint in Stripe, replay a test event with the Stripe CLI, confirm one `WebhookEvent` row per event id; only then flip a paywall flag if/when Lucy decides.
