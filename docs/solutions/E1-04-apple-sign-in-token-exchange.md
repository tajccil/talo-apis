# US-E1-API-4 · Apple Sign-In token exchange

> **Ticket:** [E1-04](../epics/E1-04-apple-sign-in-token-exchange.md) · GitLab [#16](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/16)
> **Epic:** E1 — Auth and Calendar Foundation · **Branch:** `feature/E1-auth-and-calendar-foundation`
> **Completed:** 2026-07-09 · **Status:** ✅ Done

## The task / issue
Support "Sign in with Apple" for the mobile app: verify the native identity
token Apple's SDK returns and issue the app's own session, matching an
existing account by email where one exists.

## What we found
No Apple auth path existed — only Google/Microsoft (OAuth) and email/password.

## How we solved it
- **`app/auth/apple_auth.py`** — verifies the Apple identity token's signature,
  audience, issuer, and expiry against Apple's published keys.
- **`app/auth/routes.py::apple_mobile_signin`** (`POST /api/auth/apple/mobile`)
  — `_upsert_user_from_apple_claims`: creates a new user or attaches to an
  existing account matched by email (so a user who already registered via
  Google/password and later uses "Sign in with Apple" lands on the same
  account rather than a duplicate).
- **`app/models/user.py`** — added `apple_subject_id` alongside the existing
  `google_subject_id`.

## Acceptance criteria — result
- [x] Valid Apple token issues a session → covered in `test_apple_auth.py`
- [x] Invalid/tampered token → 401 → same file
- [x] Matches an existing user by email rather than duplicating → same file

## Tests
`backend/tests/test_apple_auth.py` — token validation, invalid-token 401, and
existing-user-by-email matching, all passing.

## Notes / follow-ups
- None outstanding for this story.
