# US-E1-API-1 · Email password registration and login

> **Epic:** [E1 — Auth and Calendar Foundation](E1-00-epic-auth-and-calendar-foundation.md) · Priority **P0** · Due **2026-07-11**  
> **Milestone:** Phase 2 — W1 Foundation · GitLab [#13](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/13)  
> **Branch:** `feature/E1-auth-and-calendar-foundation`  
> **Status:** ✅ Done

#### User story
**AS A** new user
**I WANT** to register and sign in with email and password
**SO THAT** I can use TALO without OAuth

#### Acceptance criteria
- Given valid email password when POST /api/auth/register then account created and session issued
- Given valid credentials when POST /api/auth/login then session issued
- Given forgot password when reset flow triggered then email sent
- Given password when stored then Argon2id hash used
- Given signup when password in HIBP corpus then rejected with clear error
- Given 5 failed login attempts when within 15min then account locked 15min
- Given successful login when session created then session ID regenerated
- Given auth endpoint when exceeded then 5 req/min/IP rate limit returns 429
- Given register with an email already used by a Google-only account (no password) then reject with a distinct "account exists, use Google sign-in" error

#### Context
First non-OAuth identity path for TALO, and the only W1 auth story with no external credential blocker. Today `models/user.py::User` is Google-only: `google_subject_id` is `required=True, unique=True`, no password field exists anywhere.

#### Current codebase state
- `backend/app/models/user.py::User` — add `password_hash`, `failed_login_attempts`, `locked_until`, `password_reset_token_hash`, `password_reset_expires_at`. Relax `google_subject_id` to `unique=True, sparse=True` (optional) since password-only users won't have one.
- `backend/app/auth/routes.py::auth_bp` (`/api/auth`, has `/login/google`, `/logout`, `/me`, `/google/mobile`) — add new routes here, same blueprint.
- `backend/app/auth/session.py::issue_session_token`/`login_required`/`set_session_cookie` are provider-agnostic — reuse unchanged.
- `requirements.txt` has no password-hashing lib — add `argon2-cffi`. No SMTP/email provider exists anywhere in the codebase.
- `app/config.py` has `OAUTH_RATE_LIMIT` consumed via `Flask-Limiter`'s `limiter.limit(callable)` pattern (`auth/routes.py::_oauth_limit`) — add `AUTH_PASSWORD_RATE_LIMIT` the same way.

#### Scope
- In: register, login, forgot/reset password, Argon2id hashing, HIBP rejection, lockout, rate limit, SMTP email delivery for the reset link.
- Out: MFA, email verification on signup, touching the Google OAuth routes.

_Update:_ real email delivery landed — `send_password_reset_email` now sends over SMTP (`backend/app/auth/password_service.py`, config in `SMTP_*` env vars) when `SMTP_HOST` is set, and falls back to logging the link (fail-open, same pattern as the HIBP check) when it isn't configured or the relay is unreachable.

#### Technical approach
- New `backend/app/auth/password_service.py` (logic only, no Flask context, mirrors `*_service.py` split used elsewhere): `hash_password`/`verify_password` (`argon2.PasswordHasher`, Argon2id default); `is_password_breached(raw)` — SHA1 k-anonymity check against `https://api.pwnedpasswords.com/range/{prefix}` via `requests`, `timeout=10`, **fail-open** on HIBP error (log + allow, don't block signup on a 3rd-party outage); `MIN_PASSWORD_LENGTH = 12`; `register_lockout_failure`/`is_locked`/`reset_lockout` (5 fails in 15min → `locked_until = now+15min`); `create_reset_token`/`consume_reset_token` (`secrets.token_urlsafe(32)`, SHA-256 hash + 30min expiry stored, single-use); `send_password_reset_email(user, link)` — logs the link via `current_app.logger.info` since no email provider exists, flagged as a follow-up.
- `auth/routes.py`: `POST /register`, `POST /login`, `POST /forgot-password` (always 200, no user enumeration), `POST /reset-password` (`{token, new_password}`) — all decorated `@limiter.limit(lambda: current_app.config["AUTH_PASSWORD_RATE_LIMIT"])` (default `"5 per minute"`). Login rejects a Google-only account (no `password_hash`) with a distinct error pointing to Google sign-in.
- "Session ID regenerated" = a fresh `issue_session_token(user)` per login (JWT is stateless; already satisfied by calling it every success).
- Errors: `{"error": "<code>", "message": "...", "request_id": "..."}` per CAT 15.

#### Test plan
New `backend/tests/test_password_auth_api.py` (mongomock, `conftest.py` fixtures):
- `test_register_creates_account_and_session`
- `test_register_rejects_breached_password`
- `test_register_rejects_short_password`
- `test_register_conflicts_with_google_only_account`
- `test_login_returns_session_for_valid_credentials`
- `test_login_rejects_google_only_account`
- `test_login_locks_after_five_failures_within_window`
- `test_login_unlocks_after_window_expires`
- `test_password_auth_rate_limited`
- `test_reset_password_token_is_single_use_and_expires`

#### Manual verification
```bash
curl -X POST localhost:5000/api/auth/register -H 'Content-Type: application/json' \
  -d '{"email":"a@b.com","password":"correcthorsebattery"}'  # 201, token
curl -X POST localhost:5000/api/auth/login -H 'Content-Type: application/json' \
  -d '{"email":"a@b.com","password":"wrong"}'  # repeat 5x -> 423 account_locked
```

#### Definition of done
- [x] All acceptance criteria pass (automated tests green — 17/17 in `test_password_auth_api.py`)
- [x] `API_DOCUMENTATION.md` updated with new endpoints + error codes
- [x] `argon2-cffi` pinned in `requirements.txt`; SMTP email delivery implemented (see Scope update above)
- [x] No P0/P1 bugs open
- [ ] MR targets `stage`, branch `feature/13-email-password-auth`

#### Details
| Field | Value |
|-------|-------|
| Epic | E1 — Auth and Calendar Foundation |
| Repo | talo-apis |
| Week | W1 |
| Deadline | 2026-07-11 |
| Phase 2 features | 1 |
| Dependencies | — |
| Deliverables | POST /api/auth/register; /api/auth/login; password reset |

#### Development workflow (CAT 10)
- Branch: `feature/<issue-iid>-<short-slug>` (use GitLab issue IID after creation)
- MR target: `stage` (requires approver review per CortexCraft CI/CD standard)
- Definition of done: all acceptance criteria pass; no P0/P1 bugs

#### Standards applicable
- [ ] CAT 02 (auth)
- [ ] CAT 15 (API)

---
_Assigned by **tajccil** per Phase 2 plan. Source: `talo/epics-and-stories.csv`._

---

## Definition of Done (local workflow)

- [ ] Implementation complete
- [ ] All acceptance criteria above verified
- [ ] Tests written and passing (all test cases green)
- [ ] Committed on branch `feature/E1-auth-and-calendar-foundation` and pushed to GitLab
- [ ] Ticket [#13](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/13) status updated

