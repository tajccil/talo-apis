# US-E1-API-2 · Harden Google OAuth and mobile token exchange

> **Ticket:** [E1-02](../epics/E1-02-harden-google-oauth-and-mobile-token-exchange.md) · GitLab [#14](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/14)
> **Epic:** E1 — Auth and Calendar Foundation · **Branch:** `feature/E1-auth-and-calendar-foundation`
> **Completed:** 2026-07-08 · **Status:** ✅ Done

## The task / issue
Harden the existing Google OAuth sign-in: enforce PKCE (S256), never leak the
client secret to a caller, and rate-limit the auth endpoints against abuse —
plus support the mobile app exchanging a native Google id_token directly.

## What we found
Google sign-in worked but wasn't verified against PKCE downgrade or secret
leakage, and had no dedicated rate limit distinct from the general API limiter.

## How we solved it
- **`app/integrations/google/auth.py`** — `build_authorization_url` generates a
  PKCE code verifier/challenge with `S256` (never `plain`), and the
  authorization URL response never includes `client_secret` in any field.
- **`app/config.py`** — `OAUTH_RATE_LIMIT` tightened to "5 per minute", applied
  via `@limiter.limit` on the login/callback routes.
- **`app/auth/routes.py::google_mobile_signin`** — `POST /api/auth/google/mobile`
  verifies a native id_token (audience/issuer/expiry) server-side and issues the
  same session JWT as the web OAuth flow.

## Acceptance criteria — result
- [x] PKCE uses S256, not plain → `test_authorization_url_uses_pkce_s256`
- [x] Client secret never exposed to the client → `test_authorization_url_never_exposes_client_secret`
- [x] Rate limited at 5/min → `test_oauth_rate_limit_enforced_at_5_per_minute`
- [x] Mobile id_token exchange issues a session → covered in `test_oauth.py`'s mobile-signin tests

## Tests
`backend/tests/test_oauth.py` — PKCE, secret-leakage, and rate-limit assertions
all passing.

## Notes / follow-ups
- None outstanding for this story.
