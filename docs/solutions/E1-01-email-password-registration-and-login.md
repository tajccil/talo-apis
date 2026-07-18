# US-E1-API-1 · Email password registration and login

> **Ticket:** [E1-01](../epics/E1-01-email-password-registration-and-login.md) · GitLab [#13](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/13)
> **Epic:** E1 — Auth and Calendar Foundation · **Branch:** `feature/E1-auth-and-calendar-foundation`
> **Completed:** 2026-07-08 · **Status:** ✅ Done

## The task / issue
Add a plain email/password account path alongside Google/Microsoft/Apple OAuth —
register, log in, recover a forgotten password, and lock out repeated failed
attempts — issuing the same session JWT the OAuth flows already use.

## What we found
Only OAuth-based sign-in existed; there was no `password_hash` field usage, no
lockout/rate-limiting, and no reset-token flow.

## How we solved it
- **`app/auth/routes.py`** — `POST /register`, `POST /login`, `POST /forgot-password`,
  `POST /reset-password`. Register/login both issue a session JWT via
  `issue_session_token` and set the same httpOnly cookie the OAuth flows use, so
  the SPA can't tell the two paths apart afterward.
- **`app/auth/password_service.py`** — Argon2id hashing (`hash_password`/
  `verify_password`), a fail-open HIBP breach check (`is_password_breached` —
  never blocks registration if the HIBP API is unreachable), account lockout
  after 5 failed attempts for 15 minutes (`register_failed_login`/`is_locked`/
  `reset_lockout`), and single-use password-reset tokens.
- **Conflict handling** — registering an email that already has an OAuth-only
  account (no `password_hash`) returns `account_exists_use_oauth` rather than
  silently attaching a password to someone else's Google account.
- **Rate limiting** — `AUTH_PASSWORD_RATE_LIMIT` ("5 per minute") on all four
  routes via the shared `limiter`.

## Acceptance criteria — result
- [x] Register with email+password issues a session → `test_register_issues_session`
- [x] Weak/breached passwords rejected → `test_register_rejects_weak_password`, `test_register_rejects_breached_password`
- [x] Login verifies Argon2id hash → `test_login_succeeds_with_correct_password`
- [x] Repeated failures lock the account for 15 min → `test_login_locks_after_five_failures`
- [x] OAuth-only account can't password-login → `test_login_oauth_only_account_rejected`
- [x] Forgot/reset password round-trip, single-use token → `test_reset_password_*`
- [x] Rate limited at 5/min → `test_*_rate_limit_enforced`

## Tests
`backend/tests/test_password_auth_api.py` — 21 tests, all passing (includes the
SMTP-send and logging-fallback paths for the reset email).

## Notes / follow-ups
- Password reset emails degrade to a log line when SMTP isn't configured (never
  blocks the flow in dev/test).
