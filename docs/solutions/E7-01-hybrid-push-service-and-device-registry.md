# US-E7-API-1 · Hybrid push service and device registry

> **Ticket:** [E7-01](../epics/E7-01-hybrid-push-service-and-device-registry.md) · GitLab [#32](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/32)
> **Epic:** E7 — Notifications and Paywall · **Branch:** `feature/32-us-e7-api-1-hybrid-push-service-and-device-registry`
> **Completed:** 2026-07-19 · **Status:** ✅ Done (push delivery shipped disabled — see Known limitations)

Backend for proactive push notifications: a device-token registry plus the
send-eligibility engine that enforces a **2/day cap** and **21:00–07:00
device-local quiet hours**. Built **future-ready** behind a pluggable
`PushClient`, but **not** wired to FCM/APNs — those credentials do not exist yet
(blocked on Lucy hosting + FCM/APNs). Ships with `PUSH_ENABLED=false`, so every
send is a structured *"push disabled"* no-op that never fakes a delivery. Going
live later means replacing one class.

- **Scope:** backend only (API-1). No paywall (API-2), no scheduler, no frontend.
- **Additive:** all new files except a handful of pre-approved, append-only wiring
  edits; `PUSH_ENABLED=false` ⇒ zero behavioural change to any existing flow.

---

## 1. Architecture

```
native app / HTTP client
   │  POST /api/push/register | /unregister        (JSON)
   ▼
app/api/push.py            ← blueprint: @login_required, envelope validation,
   │                          request_id, PushValidationError → 400. No logic.
   ▼
app/push/push_service.py   ← registry (upsert/soft-delete, user-scoped) +
   │                          eligibility (quiet hours, 2/day cap) + orchestration
   ├─ models/device_token.py           (DeviceToken — the registry)
   ├─ models/push_notification_log.py  (PushNotificationLog — the cap ledger)
   └─ app/push/push_client.py          ← PushClient ABC
          ├─ DisabledPushClient   (default: structured no-op, never fakes a send)
          └─ FcmApnsPushClient    (stub: iOS→APNs / Android→FCM; wired later)
   reuses: integrations/core/circuit_breaker.py  (10s timeout + breaker, fail-closed)
           auth/session.login_required + g.current_user

Daily-Brief integration:
app/api/brief.py  GET /api/brief → (after the brief is built) a single wrapped,
   guarded send_push_if_enabled(user, "brief_ready", …). No-op while disabled;
   any failure is swallowed and can never affect the brief response.
```

### Request flow
`login_required` sets `g.current_user` → route mints a `request_id` → validates the
JSON envelope → calls the service → `to_public_dict()` → `_ok(...)` with the
`X-Request-Id` header. A `PushValidationError` becomes a structured 400.

### Registration / re-registration flow
Validate `platform ∈ {ios,android}`, non-empty `push_token`, integer
`timezone_offset_minutes` in range. Upsert by `(user_id, push_token)`: an existing
row is updated (platform/offset/`updated_at`), a previously soft-deleted row is
**revived** (`deleted_at=None`, `enabled=True`). Never a duplicate.

### Unregister flow
Idempotent soft-delete scoped to the user (stamp `deleted_at`, `enabled=False`).
Once `push_token` is well-formed the endpoint always returns `200
{"unregistered": true}` — it never reveals whether the token existed or belonged
to someone else.

### Push-sending flow (`send_push_if_enabled`)
1. `PUSH_ENABLED` off → no-op `False`.
2. no enabled, non-deleted `DeviceToken` → no-op `False`.
3. device-local quiet hours (21:00–07:00) → suppressed `False`.
4. daily cap reached for the device-local day → suppressed `False`.
5. otherwise deliver to each device via `PushClient.send` wrapped in the circuit
   breaker + timeout; on at least one real send, write **one** `PushNotificationLog`
   row (the cap ledger) and return `True`.

### Quiet-hour flow
`local = now_utc + timedelta(minutes=offset)`; quiet if `local.hour >= 21 or
local.hour < 7`. Start inclusive, end exclusive: **21:00:00 suppressed, 07:00:00
allowed** ("suppressed until 07:00").

### Daily-cap flow
`device_local_date = (now_utc + offset).date()` as `YYYY-MM-DD`. The cap counts
`PushNotificationLog` rows for `(user_id, device_local_date)` against
`PUSH_DAILY_CAP` (2). It resets at the user's **local** midnight, not UTC midnight.

### Authentication / authorization flow
Every route `@login_required`. Every query keyed on `str(g.current_user.id)`. IDs
and tokens from the request body are never trusted to select another user's data.

### Error-handling flow
Structured `{"error","message","request_id"}` + `X-Request-Id`. Validation → 400;
missing session → 401 (shared auth envelope). A send failure never raises and never
500s — it fails closed to `False`.

### Timeout flow
The real client will call FCM/APNs with `requests(..., timeout=PUSH_SEND_TIMEOUT_SECONDS)`
(10s). The service wraps every `client.send` in the shared `CircuitBreaker` and
catches `CircuitOpenError` / `Timeout` / `ConnectionError` / any exception → returns
a non-sent `PushResult`, so an unresponsive upstream can never hang the caller.

### Push-disabled flow
`build_push_client` returns `DisabledPushClient` when `PUSH_ENABLED` is off **or** no
credential is present. Its `send()` returns `PushResult(status="push_disabled",
sent=False)` — an explicit, observable no-op. `send_push_if_enabled` short-circuits
before that at step 1 while the flag is off.

### Future FCM/APNs flow
Implement `FcmApnsPushClient.send` (iOS→APNs via `APNS_*`, Android→FCM via
`FCM_SERVER_KEY`), set `PUSH_ENABLED=true` + credentials. Routes, service, models,
and tests are unchanged — that class is the only thing that moves.

---

## 2. Design decisions
- **Pluggable client, mirroring E6 voice.** The route/service/model layers never
  know the delivery backend; swapping the no-op for real FCM/APNs is one class +
  one branch in `build_push_client`.
- **Never fake a send.** Disabled/suppressed/failed outcomes are all `sent=False`;
  a `PushNotificationLog` row (and the `True` return) exists only for a real send.
- **Cap counts by device-local day, in a ledger.** `PushNotificationLog` *is* the
  rate-limit state, so the cap survives restarts and needs no scheduler.
- **Reuse the existing circuit breaker** (`integrations/core/circuit_breaker.py`),
  imported as-is — it was written with US-E7-API-1 named as an intended consumer.
- **Brief hook at the route layer only.** The single integration point is a wrapped
  call in `brief.py`; brief business logic (`app/brief/**`) is untouched.
- **Token is write-only.** `to_public_dict()` omits `push_token`, like
  `ConnectedAccount` hides its refresh token.

---

## 3. Data flow / models

**`DeviceToken`** (`device_tokens`) — the registry. Fields: `user_id`, `platform`,
`push_token`, `timezone_offset_minutes`, `enabled`, `created_at`, `updated_at`,
`deleted_at` (soft-delete, CAT 01). Indexes: `user_id`, `push_token`,
`(user_id, push_token)`, `(user_id, deleted_at)`. `to_public_dict()` →
`{id, platform, enabled, timezone_offset_minutes, created_at, updated_at}` (no token).

**`PushNotificationLog`** (`push_notification_logs`) — append-only cap ledger.
Fields: `user_id`, `notification_type`, `sent_at`, `device_local_date` (`YYYY-MM-DD`).
Indexes: `user_id`, `(user_id, device_local_date)`. One row per real send.

**`timezone_offset_minutes` convention:** minutes to **add to UTC** for device-local
time (ISO/east-positive), e.g. `-300` = America/New_York EST. The native app sends
it at registration.

---

## 4. Endpoints
| Method | Path | Auth | Body | Success |
|---|---|---|---|---|
| POST | `/api/push/register` | Yes | `{push_token, platform, timezone_offset_minutes}` | `200` public device dict |
| POST | `/api/push/unregister` | Yes | `{push_token}` | `200 {"unregistered": true}` |

Full request/response/error tables: `API_DOCUMENTATION.md` → *Push notifications*.
Auto-published in the OpenAPI spec (`/api/openapi.json`, Swagger `/api/docs`).

---

## 5. Configuration (`app/config.py`, documented in `backend/.env.example`)
| Var | Default | Purpose |
|---|---|---|
| `PUSH_ENABLED` | `false` | Master switch for outbound push. |
| `FCM_SERVER_KEY` | `""` | Android/FCM credential (consulted only when enabled). |
| `APNS_KEY_ID` / `APNS_TEAM_ID` / `APNS_AUTH_KEY` | `""` | iOS/APNs credentials. |
| `PUSH_SEND_TIMEOUT_SECONDS` | `10` | Per-send upstream timeout. |
| `PUSH_DAILY_CAP` | `2` | Max pushes per user per device-local day. |

---

## 6. Validation & error codes
| Field / condition | Result |
|---|---|
| `platform` not `ios`/`android` | `400 invalid_platform` |
| `push_token` missing/empty | `400 invalid_push_token` |
| `timezone_offset_minutes` missing / non-int / bool / out of `-720..840` | `400 invalid_timezone` |
| body not a JSON object / malformed | `400 validation_error` |
| unregister `push_token` missing/empty | `400 validation_error` |
| no/expired session | `401 unauthorized` (shared envelope) |

---

## 7. Edge cases handled
- Duplicate registration → upsert, no duplicate row.
- Re-registration after unregister → revives the soft-deleted row.
- Wrong-user unregister/send → excluded by user-scoping; non-leaky `200`.
- Multiple devices per user → all delivered to, but **one** ledger row per event.
- Multiple users → cap and registry fully isolated.
- Boundary 21:00:00 suppressed / 07:00:00 allowed.
- Exactly two sends today → third suppressed; a different device-local day resets it.
- Different timezone offsets shift both quiet hours and the cap day.
- Soft-deleted/disabled device → never sent to.
- Timeout / connection error / unexpected exception / open circuit → fail closed, no raise, no ledger row.
- Half-configured (`PUSH_ENABLED=true`, no creds) → disabled no-op, never crashes.

---

## 8. Acceptance criteria — result
- [x] **Device token registered → stored** → `POST /register` upserts `DeviceToken` (`test_register_stores_token`).
- [x] **Brief ready + push enabled → sent** → `send_push_if_enabled(..., "brief_ready", ...)` wired into `GET /api/brief` (`test_send_delivers_within_limits`).
- [x] **2 pushes today, 3rd suppressed** → `sends_today >= PUSH_DAILY_CAP` (`test_send_suppressed_after_two_per_day`).
- [x] **21:00–07:00 device-local suppressed until 07:00** → `is_quiet_hours` + boundary tests.
- [x] **Outbound call times out at 10s + circuit breaker, no hang** → `PUSH_SEND_TIMEOUT_SECONDS` + reused `CircuitBreaker` (`test_send_fails_closed_on_timeout`, `test_circuit_opens_after_repeated_failures`).
- [x] **Errors are structured JSON with `request_id`** → `_err` + `X-Request-Id` (`test_register_rejects_invalid_platform`).
- [x] **Another user's token excluded; all queries scoped to `g.current_user`** → `test_unregister_cannot_delete_another_users_token`, `test_cap_is_scoped_per_user`.

---

## 9. Testing strategy
`backend/tests/test_push_api.py` (53 tests): auth, validation (platform/token/tz/JSON),
idempotency & revival, multi-device/multi-user isolation, wrong-user authorization,
quiet-hours boundaries, cap + day-reset + per-user scoping, fail-closed on
timeout/connection/exception, circuit-breaker open path, disabled-client no-op,
model serialization + declared indexes, blueprint + OpenAPI wiring, and erasure purge.
A `FakePushClient`/`RaisingPushClient` inject delivery outcomes; no real FCM/APNs is
ever contacted; an autouse fixture resets the process-wide breaker between tests.

```
tests/test_push_api.py .................................................... 53 passed
full suite: 1584 passed, 1 skipped (no regressions across E0–E6)
```

---

## 10. Future FCM/APNs migration
1. Provision FCM (`FCM_SERVER_KEY`) and/or APNs (`APNS_KEY_ID/TEAM_ID/AUTH_KEY`).
2. Implement `FcmApnsPushClient.send` — real HTTP with `timeout=PUSH_SEND_TIMEOUT_SECONDS`,
   iOS→APNs / Android→FCM, returning `PushResult(sent=True)` on 2xx.
3. Set `PUSH_ENABLED=true`. No other code changes; existing tests keep passing.
4. Consider a real scheduler for time-based triggers (see Known limitations).

---

## 11. Known limitations
- **Push delivery is disabled at ship** (`PUSH_ENABLED=false`) — no FCM/APNs
  credentials yet. Registry + eligibility are fully live and unit-tested against a
  mocked client; live end-to-end delivery is verified once credentials land.
- **No scheduler.** Per scope, the `brief_ready` send fires synchronously from the
  `GET /api/brief` request path (MVP), not a server-side timer. Quiet-hours *release*
  ("send at 07:00") therefore isn't auto-triggered; a real scheduler is future work
  and noted here as the follow-up.

---

## 12. Manual verification
```bash
TOKEN=<session-jwt>
# register → 200
curl -sX POST localhost:5000/api/push/register -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"push_token":"ExponentPushToken[abc123]","platform":"ios","timezone_offset_minutes":-300}'
# invalid platform → 400 invalid_platform
curl -sX POST localhost:5000/api/push/register -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{"push_token":"t","platform":"windows","timezone_offset_minutes":0}'
# no auth → 401
curl -sX POST localhost:5000/api/push/register -H 'Content-Type: application/json' -d '{}'
# unregister → 200 {"unregistered":true}
curl -sX POST localhost:5000/api/push/unregister -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{"push_token":"ExponentPushToken[abc123]"}'
# brief loads normally with push disabled (no-op)
curl -s localhost:5000/api/brief -H "Authorization: Bearer $TOKEN" | head -c 120
```

---

## 13. Rollback plan
- **Instant, no deploy:** delivery is already off (`PUSH_ENABLED=false`). If a live
  push misbehaves after enablement, set `PUSH_ENABLED=false` (or clear the FCM/APNs
  creds) and the system reverts to a disabled no-op — the registry endpoints keep
  working.
- **Full revert:** the change is additive; reverting the branch removes the two
  collections, the `push` package/blueprint, and the pre-approved wiring lines with
  no data migration (the new collections are self-contained; erasure simply stops
  listing two optional collections that then don't exist).

---

## 14. Deployment checklist
- [ ] Deploy with `PUSH_ENABLED=false` (default) — ship registry only.
- [ ] Native app (talo-native#29) points at `/api/push/register` and sends the UTC offset.
- [ ] Mongo indexes auto-created on first write (`device_tokens`, `push_notification_logs`).
- [ ] When FCM/APNs land: set creds, implement `FcmApnsPushClient`, flip `PUSH_ENABLED=true`, verify one push/day and none 21:00–07:00 device-local.
