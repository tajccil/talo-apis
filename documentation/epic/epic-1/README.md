# Epic E1 — Auth & Calendar Foundation

> **Priority** P0 · **Status** ✅ Implemented (6 API stories + 2 follow-on tickets, tests green) · Branch `2-epic-e1-auth-and-calendar-foundation`
> Internal spec: [`../../../docs/epics/E1-00-epic-auth-and-calendar-foundation.md`](../../../docs/epics/E1-00-epic-auth-and-calendar-foundation.md)

## Why this epic exists

TALO's core value — a unified Daily Brief across fragmented calendars — is impossible until users can **authenticate** and TALO can **read their calendars**. E1 delivers that foundation: three sign-in paths (email/password, Google, Apple), a second calendar provider (Microsoft/Outlook), device calendar sync (iOS EventKit), and the **unified events feed** everything downstream consumes.

| Ticket | Title | Delivers | Doc |
|--------|-------|----------|-----|
| **US-E1-API-1** | Email/password registration & login | `/api/auth/register`, `/login`, `/forgot-password`, `/reset-password` (Argon2id, HIBP, lockout) | [E1-01-email-password-auth.md](E1-01-email-password-auth.md) |
| **US-E1-API-2** | Harden Google OAuth | PKCE S256 verified, 5 req/min limit, no-secret-leak tests | [E1-02-harden-google-oauth.md](E1-02-harden-google-oauth.md) |
| **US-E1-API-3** | Microsoft OAuth + Graph calendar | `/api/auth/login/microsoft` + callback, read-only Outlook events | [E1-03-microsoft-oauth-graph-calendar.md](E1-03-microsoft-oauth-graph-calendar.md) |
| **US-E1-API-4** | Apple Sign-In | `POST /api/auth/apple/mobile` (JWKS verify) | [E1-04-apple-signin.md](E1-04-apple-signin.md) |
| **US-E1-API-5** | Calendar aggregator | `GET /api/calendar/events` — merged/deduped/sorted | [E1-05-calendar-aggregator.md](E1-05-calendar-aggregator.md) |
| **US-E1-API-6** | iOS EventKit sync | `POST /api/calendar/ios-sync` (full-replace) | [E1-06-ios-eventkit-sync.md](E1-06-ios-eventkit-sync.md) |
| **E1-07** (follow-on) | Microsoft Graph services | Contacts, To Do, OneNote, Teams connectors on the Microsoft token | [E1-07-microsoft-graph-services.md](E1-07-microsoft-graph-services.md) |
| **E1-08** (follow-on) | Provider-aware automation routing | Chat automation routes to Google/Microsoft by connected provider; Outlook calendar writes + task parity | [E1-08-provider-aware-automation-routing.md](E1-08-provider-aware-automation-routing.md) |

## Status & test coverage

- ✅ All six API stories + two follow-on tickets implemented on `2-epic-e1-auth-and-calendar-foundation`, one commit per ticket.
- ✅ Full backend suite green: **464 passed** (1 known env-specific crypto-tamper skip). Run in a throwaway container: `docker run --rm -v $PWD:/repo -w /repo/backend mcp-backend:latest python -m pytest -q -p no:warnings`.
- ✅ `API_DOCUMENTATION.md` §16 and `backend/.env.example` updated; `argon2-cffi` pinned.
- ⚠️ **Credential blockers** (code complete, need real creds for a live round-trip):
  - **Microsoft** (E1-03) needs an Azure AD / Entra app registration (`MICROSOFT_OAUTH_*`).
  - **Apple** (E1-04) needs an Apple Developer Services ID (`APPLE_CLIENT_ID`).
  - Both are tested end-to-end with **mocked** HTTP/JWKS, so the code paths are verified.

## How the pieces fit

```
 Sign in ──►  email/password  ─┐
              Google OAuth      ├─►  app session JWT (cookie or Bearer)  ─┐
              Apple id_token   ─┘                                         │
                                                                          ▼
 Connect ──► Google Calendar (OAuth) ─┐                        every /api/calendar/* call
             Outlook (Microsoft OAuth)├─► sources ─► GET /api/calendar/events
             iOS EventKit (push sync) ─┘             (merge · dedupe · sort)
```

---

## How to run & authenticate (shared by all E1 tickets)

- **Base URL (dev):** `http://localhost:5000` — `docker compose up -d` (see [epic-0 README](../epic-0/README.md#how-to-run-the-backend)).
- **Session:** every protected endpoint accepts the app session as an httpOnly **cookie** (browser) or an **`Authorization: Bearer <jwt>`** header (mobile/scripts). E1 adds three ways to obtain that session (email/password, Google, Apple) — all return the same JWT shape `{"token","user"}`.
- **Rate limits:** auth endpoints are capped at **5 req/min/IP** (`OAUTH_RATE_LIMIT`, `AUTH_PASSWORD_RATE_LIMIT`), returning `429` when exceeded.
- **New env vars** (`backend/.env.example`): `AUTH_PASSWORD_RATE_LIMIT`, `PASSWORD_BREACH_CHECK_ENABLED`, `MICROSOFT_OAUTH_CLIENT_ID/SECRET`, `MICROSOFT_TENANT_ID`, `MICROSOFT_OAUTH_REDIRECT_URI`, `APPLE_CLIENT_ID`.
- **Error shape (all endpoints):** `{"error":"<slug>","message":"<text>"}` with an HTTP status.

Set `$TOKEN` for the examples with any of: `POST /api/auth/register`, `/login`, `/google/mobile`, or `/apple/mobile` → copy the `token` from the response.
