# E1 — Auth and Calendar Foundation  ·  Epic

> **Epic** · Priority **P0** · Due **2026-07-25** · GitLab [#2](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/2)  
> **Branch for this epic:** `feature/E1-auth-and-calendar-foundation`  
> **Stories:** 6 · **Status:** ⬜ Todo

## Stories in this epic

| Order | Ticket | Priority | Due | Week | Status | File |
|-------|--------|----------|-----|------|--------|------|
| 1 | **US-E1-API-1** Email password registration and login [#13](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/13) | P0 | 2026-07-11 | W1 | ⬜ | [E1-01-email-password-registration-and-login.md](E1-01-email-password-registration-and-login.md) |
| 2 | **US-E1-API-2** Harden Google OAuth and mobile token exchange [#14](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/14) | P0 | 2026-07-11 | W1 | ⬜ | [E1-02-harden-google-oauth-and-mobile-token-exchange.md](E1-02-harden-google-oauth-and-mobile-token-exchange.md) |
| 3 | **US-E1-API-3** Microsoft OAuth and Graph calendar read [#15](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/15) | P0 | 2026-07-18 | W2 | ⬜ | [E1-03-microsoft-oauth-and-graph-calendar-read.md](E1-03-microsoft-oauth-and-graph-calendar-read.md) |
| 4 | **US-E1-API-4** Apple Sign-In token exchange [#16](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/16) | P0 | 2026-07-25 | W3 | ⬜ | [E1-04-apple-sign-in-token-exchange.md](E1-04-apple-sign-in-token-exchange.md) |
| 5 | **US-E1-API-5** Calendar aggregator and unified events API [#17](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/17) | P0 | 2026-07-25 | W3 | ⬜ | [E1-05-calendar-aggregator-and-unified-events-api.md](E1-05-calendar-aggregator-and-unified-events-api.md) |
| 6 | **US-E1-API-6** iOS EventKit sync endpoint [#18](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/18) | P0 | 2026-07-25 | W3 | ⬜ | [E1-06-ios-eventkit-sync-endpoint.md](E1-06-ios-eventkit-sync-endpoint.md) |

---

## Epic summary

TALO's core value proposition — a unified Daily Brief across fragmented calendars — is impossible until users can authenticate and TALO can read their calendars. This epic delivers that foundation: email/password auth (for users without a Google/Microsoft/Apple account they want to link), hardened Google OAuth with PKCE and mobile token exchange, Microsoft OAuth + Graph calendar read, Apple Sign-In, a calendar aggregator that merges and dedupes events across all connected providers, and an iOS EventKit sync endpoint so device-local Apple Calendar events are included. Per the Executive Summary's Success Metrics, ≥80% of onboarded users must connect ≥1 calendar by W8 — none of that is possible without this epic. It is flagged P0 and required for the Phase 1 MVP (see MVP Definition: "E1 Auth & Calendar Foundation").

Today the `User` model (`backend/app/models/user.py`) is Google-only: `google_subject_id` is a required unique field and there is no password field at all. Every story in this epic either adds a new auth path alongside that Google identity or adds a new calendar source that feeds the same unified events contract.

## Child stories (talo-apis)

| IID | Title | Priority | Week |
|-----|-------|----------|------|
| #13 | [US-E1-API-1] Email password registration and login | P0 | W1 |
| #14 | [US-E1-API-2] Harden Google OAuth and mobile token exchange | P0 | W1 |
| #15 | [US-E1-API-3] Microsoft OAuth and Graph calendar read | P0 | W2 |
| #16 | [US-E1-API-4] Apple Sign-In token exchange | P0 | W3 |
| #17 | [US-E1-API-5] Calendar aggregator and unified events API | P0 | W3 |
| #18 | [US-E1-API-6] iOS EventKit sync endpoint | P0 | W3 |

See also talo-native#2 for the native-side stories in this epic.

## Dependencies / blockers

- US-E1-API-3 (Microsoft) is blocked on Lucy providing Microsoft Entra + Graph credentials (see epics-and-stories.md Credential blockers table, needed by W2).
- US-E1-API-4 (Apple) is blocked on Apple Developer credentials (needed by W3).
- US-E1-API-5 (aggregator) depends on US-E1-API-3 landing first (it aggregates Google + Outlook + iOS-synced events).

## Epic-level Definition of Done

- [ ] All P0 child stories' acceptance criteria pass (all six stories above are P0)
- [ ] `POST /api/auth/register`, `POST /api/auth/login`, password reset, `POST /api/auth/google/mobile`, Microsoft OAuth login/connect, `POST /api/auth/apple/mobile`, `GET /api/calendar/events`, and `POST /api/calendar/ios-sync` are all documented in `API_DOCUMENTATION.md`
- [ ] Auth rate limiting (5 req/min/IP per NFR) and Argon2id password hashing are in place per CAT 02
- [ ] No P0/P1 bugs open on any child story
- [ ] Native side (talo-native#2) can authenticate and pull a merged calendar feed end-to-end against this epic's endpoints

