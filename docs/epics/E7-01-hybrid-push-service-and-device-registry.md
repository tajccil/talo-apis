# US-E7-API-1 · Hybrid push service and device registry

> **Epic:** [E7 — Notifications and Paywall](E7-00-epic-notifications-and-paywall.md) · Priority **P1** · Due **2026-08-15**  
> **Milestone:** Phase 2 — W6 Push + Voice + Terms · GitLab [#32](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/32)  
> **Branch:** `feature/E7-notifications-and-paywall`  
> **Status:** ⬜ Todo

#### User story
**AS A** user
**I WANT** push for brief travel gift within limits
**SO THAT** timely nudges without spam

#### Acceptance criteria
- Given device token when registered then stored
- Given brief ready when server push enabled then notification sent
- Given 2 pushes today when third trigger then suppressed
- Given 21:00-07:00 device local time when a push would fire then it is suppressed until 07:00 (Feature 7: "timely nudges capped at 2/day with quiet hours 21:00–07:00 device local time")
- Given an outbound FCM/APNs call when it does not respond, then the call times out at 10s and is wrapped by a circuit breaker rather than hanging the caller (NFR: "other outbound HTTP: 10s with circuit breakers")
- Given a push registration or send error, when returned to the caller/logs, then it is structured JSON with a `request_id` (CAT 15 / Security Requirements)
- Given a device token belonging to another user, when any push operation runs, then it is excluded — all queries are scoped to `g.current_user` (Security Requirements: "user-scoped queries on all profile/calendar/suggestion data")

#### Context
Part of Epic E7 (Notifications and Paywall), Feature 7 in the spec ("Push Notifications"). This is the P1 half of E7 (the paywall half, US-E7-API-2, is P2/lower confidence — kept separate). Blocked on two credential/infra items called out in the Credential Blockers table: **Lucy hosting** and **FCM/APNs** — both needed by W6. This story is consumed directly by `talo-native#29` (US-E7-NAT-1), which registers the device token from the app and independently enforces a client-side cap/quiet-hours as defense-in-depth; this API story is the server-side source of truth for the 2/day cap and the endpoint the native app calls to register.

#### Current codebase state
- No device-token/push models or blueprint exist yet — confirmed via `backend/app/models/` (only `user.py`, `connected_account.py`, `automation_workflow.py`, `automation_run.py`, `audit_log.py`) and `backend/app/api/` (only `automation.py`, `connections.py`, `maps.py`, `audit.py`). This story creates both.
- No `stripe`/FCM/APNs SDKs in `backend/requirements.txt` yet, and no circuit-breaker utility exists anywhere in `backend/app` (confirmed via grep) — build a minimal timeout wrapper here, not a shared framework; do not block on a generic circuit-breaker abstraction that doesn't exist yet.
- No scheduler/cron infra exists in this repo (no Celery, no `scripts/` background worker). Do not build one for this story — wire the send trigger as a direct function call from wherever the brief becomes "ready" (see Technical approach), not a new job queue.
- Patterns to reuse:
  - Model pattern: `Document` subclass + `meta` dict (`collection`, `indexes`) + `to_public_dict()`, UUID `_id`, `created_at`/`updated_at`, soft-delete via `deleted_at` (CAT 01) — mirror `connected_account.py`.
  - Blueprint pattern: one `Blueprint` per domain with a `url_prefix`, registered in `app/__init__.py::_register_blueprints` — mirror `app/api/maps.py` / `app/api/connections.py`.
  - Auth: `@login_required` from `app/auth/session.py`, read `g.current_user` — never trust a user id from the request body.
  - Config flags: `_bool(name, default)` helper in `app/config.py` (see `GOOGLE_AUTOMATION_ENABLED = _bool("GOOGLE_AUTOMATION_ENABLED", True)`) — add `PUSH_ENABLED = _bool("PUSH_ENABLED", False)` following the same convention, default **off** until FCM/APNs credentials exist.
- **If Lucy hosting / FCM / APNs credentials are not yet available when this is implemented**: build the full registration endpoint, model, and rate-limit/quiet-hours logic against a `PushClient` interface with `send_fcm()`/`send_apns()` methods; stub those two methods behind `PUSH_ENABLED` (default False) with a `# TODO(credentials): wire real FCM/APNs client` comment, and unit-test the rest (registration, cap, quiet hours) with a mocked `PushClient`. Do not fake a "sent" response when the flag is off — return/log a clear "push disabled" no-op instead.

#### Scope
- In scope: device token registry (register/unregister), a `push_service.py` with the send-eligibility logic (2/day cap + 21:00–07:00 device-local quiet hours), a thin `PushClient` abstraction over FCM (Android) and APNs (iOS) selected by the stored `platform`, and the call site that triggers a send when the brief is ready.
- Out of scope (other stories): notification copy/personalization beyond a plain title/body (no dependency on `US-E4-API-4` AI copy), the paywall/billing flags (`US-E7-API-2`), building a job scheduler (call `send_push_if_enabled()` synchronously from the brief-ready path for MVP; note in the MR if a real scheduler is later needed for time-based triggers like quiet-hours release), and a generic reusable circuit-breaker framework (one local timeout+retry wrapper is enough here).

#### Technical approach
- New model `backend/app/models/device_token.py::DeviceToken`:
  - Fields: `user_id` (ref/UUID str), `platform` (`"ios"|"android"`), `push_token` (str), `timezone_offset_minutes` (int, e.g. `-300`), `enabled` (bool, default `True`), `created_at`, `updated_at`, `deleted_at` (soft-delete, CAT 01).
  - `meta = {"collection": "device_tokens", "indexes": ["user_id", "push_token"]}`.
  - `to_public_dict()` per existing convention.
- New model `backend/app/models/push_notification_log.py::PushNotificationLog`:
  - Fields: `user_id`, `notification_type` (e.g. `"brief_ready"`, `"travel"`, `"gift"`), `sent_at`, `device_local_date` (str `YYYY-MM-DD`, computed at send time from `timezone_offset_minutes` — this is what the 2/day cap counts against, not UTC date).
  - `meta = {"collection": "push_notification_logs", "indexes": ["user_id", "device_local_date"]}`.
- New file `backend/app/api/push.py`:
  ```python
  push_bp = Blueprint("push", __name__, url_prefix="/api/push")

  @push_bp.post("/register")
  @login_required
  def register_device():
      data = request.get_json(force=True) or {}
      device = register_device_token(
          g.current_user, data.get("push_token"), data.get("platform"),
          data.get("timezone_offset_minutes"),
      )
      return jsonify(device.to_public_dict()), 200

  @push_bp.post("/unregister")
  @login_required
  def unregister_device():
      unregister_device_token(g.current_user, request.get_json(force=True).get("push_token"))
      return jsonify({"unregistered": True}), 200
  ```
  Register `push_bp` in `app/__init__.py::_register_blueprints`.
- New file `backend/app/push/push_service.py`:
  - `register_device_token(user, push_token, platform, timezone_offset_minutes) -> DeviceToken` — validates `platform in ("ios", "android")` (400 `{"error": "invalid_platform", ...}` otherwise per CAT 15), upserts by `(user_id, push_token)`.
  - `unregister_device_token(user, push_token) -> None`.
  - `is_quiet_hours(now_utc, timezone_offset_minutes) -> bool` — computes device-local time from offset, returns `True` if local time is within `21:00`–`07:00`.
  - `sends_today(user, device_local_date) -> int` — counts `PushNotificationLog` rows for that user/date.
  - `send_push_if_enabled(user, notification_type, title, body) -> bool` — the single entry point: no-op if `PUSH_ENABLED` is False or user has no enabled `DeviceToken`; else checks `is_quiet_hours()` (suppress) and `sends_today() >= 2` (suppress); else calls `PushClient.send(device, title, body)` wrapped in a 10s timeout (e.g. `requests` `timeout=10`, catch `Timeout`/`ConnectionError` and fail closed without raising) and logs a `PushNotificationLog` row on success.
  - `PushClient` class (or two functions `_send_fcm(token, title, body)` / `_send_apns(token, title, body)`) — real HTTP calls behind `PUSH_ENABLED`; stub raising `NotImplementedError` behind a `# TODO(credentials)` comment if FCM/APNs keys aren't configured yet, selected by `_bool` check on presence of the relevant env var so tests can mock it cleanly.
- Call site: at the end of `get_daily_brief()` (or wherever US-E3-API-1's brief generation completes) call `send_push_if_enabled(user, "brief_ready", ...)` — reuse the existing brief flow rather than building new infra, per the "no scheduler" scope note above.
- Config additions in `backend/app/config.py`: `PUSH_ENABLED = _bool("PUSH_ENABLED", False)`, `FCM_SERVER_KEY = os.getenv("FCM_SERVER_KEY", "")`, `APNS_KEY_ID`/`APNS_TEAM_ID`/`APNS_AUTH_KEY` (or equivalent) — document in `.env.example`.
- **Request/response contracts:**
  ```
  POST /api/push/register
  { "push_token": "ExponentPushToken[...]", "platform": "ios", "timezone_offset_minutes": -300 }
  → 200 { "id": "...", "platform": "ios", "enabled": true, "created_at": "..." }
  → 400 { "error": "invalid_platform", "message": "...", "request_id": "..." }
  → 401 { "error": "unauthorized", "message": "...", "request_id": "..." }

  POST /api/push/unregister
  { "push_token": "ExponentPushToken[...]" }
  → 200 { "unregistered": true }
  ```

#### Test plan
New file `backend/tests/test_push_api.py`, pytest + mongomock, using `conftest.py` fixtures (`app`, `client`, `make_user`, `auth_headers`):
- `test_register_device_requires_auth` — no `Authorization` header → 401.
- `test_register_device_stores_token` — valid payload → 200, `DeviceToken` persisted with correct `user_id`.
- `test_register_device_rejects_invalid_platform` — `platform: "windows"` → 400 `invalid_platform`.
- `test_unregister_device_removes_token`.
- `test_send_push_noop_when_push_disabled` — `PUSH_ENABLED=False` (default) → `send_push_if_enabled` returns `False`, no `PushClient` call made (assert via mock/monkeypatch, don't hit real FCM/APNs).
- `test_send_push_suppressed_after_two_per_day` — seed two `PushNotificationLog` rows for today (device-local date) → third call suppressed, mocked `PushClient.send` not called a third time.
- `test_send_push_suppressed_during_quiet_hours` — `timezone_offset_minutes` chosen so `now_utc` falls at e.g. 22:00 device-local → suppressed.
- `test_send_push_sends_within_limits_and_hours` — daytime, 0 prior sends today, mocked `PushClient.send` returns success → `PushNotificationLog` row created, function returns `True`.
- `test_send_push_fails_closed_on_timeout` — mock `PushClient.send` to raise a timeout-like exception → function returns `False`, no exception propagates.

#### Manual verification
```bash
curl -X POST http://localhost:5000/api/push/register \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"push_token":"ExponentPushToken[abc123]","platform":"ios","timezone_offset_minutes":-300}'
### Expect 200 { "id": "...", "platform": "ios", "enabled": true, ... }

curl -X POST http://localhost:5000/api/push/register \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"push_token":"tok","platform":"windows"}'
### Expect 400 { "error": "invalid_platform", ... }

curl -X POST http://localhost:5000/api/push/register -d '{}'
### Expect 401 { "error": "unauthorized", ... }
```
With `PUSH_ENABLED=true` and real/sandboxed FCM/APNs credentials, trigger a brief load for a user with a registered device and confirm exactly one push per day arrives and none arrive between 21:00–07:00 device-local.

#### Definition of done
- [ ] All acceptance criteria above pass (automated tests green)
- [ ] `API_DOCUMENTATION.md` updated with `### POST /api/push/register` and `### POST /api/push/unregister` entries (Auth required: Yes, Request, Response JSON blocks) matching the existing doc convention
- [ ] `.env.example` documents `PUSH_ENABLED`, FCM, and APNs credential variables
- [ ] No P0/P1 bugs open
- [ ] If Lucy hosting / FCM / APNs credentials were not available at implementation time, this is explicitly called out in the MR with `PUSH_ENABLED=False` left as the shipped default
- [ ] MR targets `stage`, branch `feature/32-push-service-device-registry`

#### Dependencies
- Blocked by: Lucy hosting, FCM/APNs credentials (Credential Blockers table, needed by W6)
- Blocks: `talo-native#29` (US-E7-NAT-1 — registers device token against this endpoint)

#### Details
| Field | Value |
|-------|-------|
| Epic | E7 — Notifications and Paywall |
| Repo | talo-apis |
| Week | W6 |
| Deadline | 2026-08-15 |
| Phase 2 features | 7 |
| Dependencies | Lucy hosting; FCM APNs |
| Deliverables | push_service.py; POST /api/push/register |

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
- [ ] Ticket [#32](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/32) status updated

