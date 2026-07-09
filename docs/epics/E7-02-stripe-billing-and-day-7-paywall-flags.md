# US-E7-API-2 · Stripe billing and day-7 paywall flags

> **Epic:** [E7 — Notifications and Paywall](E7-00-epic-notifications-and-paywall.md) · Priority **P2** · Due **2026-08-22**  
> **Milestone:** Phase 2 — W7 Paywall + Deploy · GitLab [#33](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/33)  
> **Branch:** `feature/E7-notifications-and-paywall`  
> **Status:** ⬜ Todo

#### User story
**AS A** product owner
**I WANT** subscription infra with nudge and hard block toggles
**SO THAT** monetisation ready when Lucy decides

#### Acceptance criteria
- Given signup when day 7 reached then nudge if PAYWALL_NUDGE_ENABLED
- Given hard flag when enabled then block
- Given Stripe test when checkout then E2E works
- Given toggles OFF when UAT then no gate
- Given checkout when Idempotency-Key header sent then duplicate requests return same response
- Given Stripe webhook when received then handler is idempotent
- Given `PAYWALL_NUDGE_ENABLED` and `PAYWALL_HARD_BLOCK_ENABLED` are unset, when the app deploys fresh, then both default to `False`/off (Rollback Plan lists these as the flags to flip; Feature 8 is explicitly "P2, lower confidence per meeting notes; OFF for UAT"; UAT Plan item 6: "Paywall toggles OFF → no gate during UAT")
- Given a billing or webhook error, when returned to the caller/logs, then it is structured JSON with a `request_id` (CAT 15)

#### Context
Part of Epic E7 (Notifications and Paywall), Feature 8 ("Day-7 Paywall") in the spec. This is explicitly the **lower-confidence, P2 half** of E7 — the Risks & Mitigations table calls out "Paywall scope uncertainty" (Impact: Low, Likelihood: High, Mitigation: "P2 priority; toggles OFF for UAT"), and the Rollback Plan names `PAYWALL_NUDGE_ENABLED` / `PAYWALL_HARD_BLOCK_ENABLED` as flags the team can flip off if something goes wrong. Build the real mechanism (Stripe checkout, webhooks, day-7 timing) so it's ready when Lucy decides to turn it on, but it must never gate the August UAT cohort by accident. Consumed by `talo-native#30` (US-E7-NAT-2, the paywall screen), which reads the billing-status fields this story produces.

#### Current codebase state
- No billing/subscription model, no Stripe SDK dependency, and no `PAYWALL_*`/`STRIPE_*` config vars exist anywhere in the codebase today (confirmed via grep of `backend/requirements.txt`, `backend/app/config.py`, `backend/.env.example`) — this story is 100% net-new.
- `User` model (`backend/app/models/user.py`) has `created_at` already — day-7 nudge timing is computed from this, no new "signup date" field needed.
- Reuse patterns: `Document` + `meta` + `to_public_dict()` + UUID `_id` + `created_at`/`updated_at`/`deleted_at` (CAT 01) as in `connected_account.py`; blueprint-per-domain registered in `app/__init__.py::_register_blueprints` as in `app/api/maps.py`; `@login_required` + `g.current_user` for authenticated endpoints (`app/auth/session.py`); `_bool(name, default)` config helper in `app/config.py` for the two feature flags.
- **Blocked on Stripe test credentials** (Credential Blockers table: "Stripe test keys | E7 paywall | W7"). If not available at implementation time: build the full `billing_service.py` (models, flag logic, day-7 nudge computation) against a `StripeClient` wrapper, and stub the actual Stripe API calls (`checkout.Session.create`, webhook signature verification) behind `# TODO(credentials): wire real Stripe test keys` with unit tests using the `stripe` Python SDK's test-mode mocking or a hand-rolled fake — never call real Stripe from tests, and never fabricate a "checkout succeeded" response when credentials are absent.

#### Scope
- **P2 / lower confidence. `PAYWALL_NUDGE_ENABLED` and `PAYWALL_HARD_BLOCK_ENABLED` must both default to `False` in every environment, including any config committed to this repo. Build the complete mechanism (models, endpoints, webhook handling, day-7 computation) but do not let it gate any user — including UAT cohort users — unless Lucy explicitly flips a flag.**
- In scope: `Subscription`/billing model, Stripe Checkout session creation endpoint, Stripe webhook endpoint (idempotent), a billing-status endpoint/field that computes "day since signup" and whether nudge/hard-block should currently apply given the flags, the two config flags themselves.
- Out of scope: actual paywall UI (native's job, `US-E7-NAT-2`), pricing/plan management UI, dunning/retry email flows, proration or plan-upgrade/downgrade logic (single plan is enough for E2E test), anything beyond what's needed to prove the Stripe test-mode checkout flow works end to end.

#### Technical approach
- New model `backend/app/models/subscription.py::Subscription`:
  - Fields: `user_id`, `stripe_customer_id`, `stripe_subscription_id` (nullable until checkout completes), `status` (`"none"|"trialing"|"active"|"canceled"|"past_due"`), `current_period_end`, `created_at`, `updated_at`, `deleted_at` (soft-delete, CAT 01).
  - `meta = {"collection": "subscriptions", "indexes": ["user_id", "stripe_customer_id"]}`.
- New model `backend/app/models/webhook_event.py::WebhookEvent` — idempotency ledger for Stripe webhooks:
  - Fields: `stripe_event_id` (unique index — this is the idempotency key), `event_type`, `processed_at`, `payload_summary` (redacted, mirror `audit_service.py`'s redaction approach — never store raw secrets).
  - Handler flow: on receipt, `if WebhookEvent.objects(stripe_event_id=event["id"]).first(): return 200` (already processed, no-op) `else` process and insert the row — this is what makes the handler idempotent per the acceptance criteria.
- New file `backend/app/billing/billing_service.py`:
  - `days_since_signup(user) -> int` — `(utcnow() - user.created_at).days`.
  - `get_billing_status(user) -> dict` — `{"day": N, "nudge_due": bool, "hard_blocked": bool, "subscription_status": "..."}`. `nudge_due = PAYWALL_NUDGE_ENABLED and days_since_signup(user) >= 7 and subscription is not active`. `hard_blocked = PAYWALL_HARD_BLOCK_ENABLED and <same condition>`. **Both flags default `False`, so both fields default `False` for every user until Lucy enables them.**
  - `create_checkout_session(user, idempotency_key) -> dict` — calls Stripe `checkout.Session.create(..., idempotency_key=idempotency_key)` (Stripe's SDK has native idempotency-key support — pass the client's `Idempotency-Key` header value straight through rather than reimplementing dedup logic).
  - `handle_webhook_event(payload, sig_header) -> None` — verifies signature via `stripe.Webhook.construct_event`, checks `WebhookEvent` idempotency ledger before applying `checkout.session.completed` / `customer.subscription.updated` / `customer.subscription.deleted` to the local `Subscription` doc.
- New file `backend/app/api/billing.py`:
  ```python
  billing_bp = Blueprint("billing", __name__, url_prefix="/api/billing")

  @billing_bp.get("/status")
  @login_required
  def billing_status():
      return jsonify(get_billing_status(g.current_user)), 200

  @billing_bp.post("/checkout")
  @login_required
  def create_checkout():
      idempotency_key = request.headers.get("Idempotency-Key")
      if not idempotency_key:
          return jsonify({"error": "missing_idempotency_key", "request_id": g.request_id}), 400
      session = create_checkout_session(g.current_user, idempotency_key)
      return jsonify(session), 200

  @billing_bp.post("/webhook")
  def stripe_webhook():  # no @login_required — Stripe calls this directly, verified by signature instead
      handle_webhook_event(request.get_data(), request.headers.get("Stripe-Signature"))
      return jsonify({"received": True}), 200
  ```
  Register `billing_bp` in `app/__init__.py::_register_blueprints`.
- Config additions in `backend/app/config.py` (follow the existing `_bool()` convention exactly): `PAYWALL_NUDGE_ENABLED = _bool("PAYWALL_NUDGE_ENABLED", False)`, `PAYWALL_HARD_BLOCK_ENABLED = _bool("PAYWALL_HARD_BLOCK_ENABLED", False)`, `STRIPE_SECRET_KEY = os.getenv("STRIPE_SECRET_KEY", "")`, `STRIPE_WEBHOOK_SECRET = os.getenv("STRIPE_WEBHOOK_SECRET", "")`. Document all four in `.env.example`.
- **Request/response contracts:**
  ```
  GET /api/billing/status
  → 200 { "day": 3, "nudge_due": false, "hard_blocked": false, "subscription_status": "none" }

  POST /api/billing/checkout
  Headers: Idempotency-Key: <client-generated-uuid>
  → 200 { "checkout_url": "https://checkout.stripe.com/...", "session_id": "cs_test_..." }
  → 400 { "error": "missing_idempotency_key", "message": "...", "request_id": "..." }
  (same Idempotency-Key replayed → same 200 body returned, no duplicate Stripe session created)

  POST /api/billing/webhook
  Headers: Stripe-Signature: t=...,v1=...
  Body: raw Stripe event JSON
  → 200 { "received": true }   (also 200 on replay of an already-processed event["id"] — idempotent no-op)
  → 400 on invalid signature
  ```

#### Test plan
New file `backend/tests/test_billing_api.py`, pytest + mongomock, mocking the `stripe` SDK (monkeypatch `stripe.checkout.Session.create` / `stripe.Webhook.construct_event` — never call real Stripe):
- `test_billing_status_defaults_to_no_gate` — fresh user, no env flags set → `nudge_due: False`, `hard_blocked: False` (locks in the "toggles OFF by default" requirement).
- `test_billing_status_nudge_due_after_day_7_when_flag_on` — `PAYWALL_NUDGE_ENABLED=True` via test config override, user `created_at` backdated 8 days, no active subscription → `nudge_due: True`.
- `test_billing_status_hard_block_when_flag_on` — same but `PAYWALL_HARD_BLOCK_ENABLED=True` → `hard_blocked: True`.
- `test_billing_status_no_gate_when_subscription_active` — active `Subscription` → both `False` regardless of day/flags.
- `test_checkout_requires_idempotency_key` — missing header → 400.
- `test_checkout_same_idempotency_key_returns_same_response` — call twice with same key, mocked Stripe call asserted to only create one real session (pass-through idempotency to Stripe SDK).
- `test_webhook_rejects_invalid_signature` — mocked `construct_event` raises `stripe.error.SignatureVerificationError` → 400.
- `test_webhook_is_idempotent_on_replay` — send the same `event["id"]` twice, assert `Subscription` is only updated once and second call still returns 200.
- `test_webhook_activates_subscription_on_checkout_completed` — mocked `checkout.session.completed` event → `Subscription.status` becomes `"active"`.

#### Manual verification
```bash
curl -H "Authorization: Bearer $TOKEN" http://localhost:5000/api/billing/status
### Expect 200 { "day": N, "nudge_due": false, "hard_blocked": false, ... } with default env (flags unset)

curl -X POST http://localhost:5000/api/billing/checkout \
  -H "Authorization: Bearer $TOKEN" -H "Idempotency-Key: $(uuidgen)" \
  -H "Content-Type: application/json"
### Expect 200 { "checkout_url": "https://checkout.stripe.com/...", "session_id": "cs_test_..." } (Stripe test mode)
### Repeat with the SAME Idempotency-Key -> identical response body, no second Stripe session created

### Use the Stripe CLI to replay a webhook event twice against /api/billing/webhook and confirm
### the Subscription document is only updated once (check WebhookEvent collection for one row per event id).
```

#### Definition of done
- [ ] All acceptance criteria above pass (automated tests green)
- [ ] `PAYWALL_NUDGE_ENABLED=False` and `PAYWALL_HARD_BLOCK_ENABLED=False` verified as the shipped defaults — confirm no gating occurs on a fresh deploy with no env overrides
- [ ] `API_DOCUMENTATION.md` updated with `### GET /api/billing/status`, `### POST /api/billing/checkout`, `### POST /api/billing/webhook` entries matching the existing doc convention
- [ ] `.env.example` documents `PAYWALL_NUDGE_ENABLED`, `PAYWALL_HARD_BLOCK_ENABLED`, `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`
- [ ] No P0/P1 bugs open
- [ ] If Stripe test credentials were not available at implementation time, this is explicitly called out in the MR
- [ ] MR targets `stage`, branch `feature/33-stripe-billing-paywall-flags`

#### Dependencies
- Blocked by: Stripe test keys (Credential Blockers table, needed by W7)
- Blocks: `talo-native#30` (US-E7-NAT-2 — paywall screen reads `GET /api/billing/status`)

#### Details
| Field | Value |
|-------|-------|
| Epic | E7 — Notifications and Paywall |
| Repo | talo-apis |
| Week | W7 |
| Deadline | 2026-08-22 |
| Phase 2 features | 8 |
| Dependencies | Stripe credentials |
| Deliverables | billing_service.py; PAYWALL_NUDGE_ENABLED; PAYWALL_HARD_BLOCK_ENABLED |

#### Development workflow (CAT 10)
- Branch: `feature/<issue-iid>-<short-slug>` (use GitLab issue IID after creation)
- MR target: `stage` (requires approver review per CortexCraft CI/CD standard)
- Definition of done: all acceptance criteria pass; no P0/P1 bugs

#### Standards applicable
- [ ] CAT 15 (API)

---
_Assigned by **tajccil** per Phase 2 plan. Source: `talo/epics-and-stories.csv`._

---

## Definition of Done (local workflow)

- [ ] Implementation complete
- [ ] All acceptance criteria above verified
- [ ] Tests written and passing (all test cases green)
- [ ] Committed on branch `feature/E7-notifications-and-paywall` and pushed to GitLab
- [ ] Ticket [#33](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/33) status updated

