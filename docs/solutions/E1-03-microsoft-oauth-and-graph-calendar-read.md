# US-E1-API-3 · Microsoft OAuth and Graph calendar read

> **Ticket:** [E1-03](../epics/E1-03-microsoft-oauth-and-graph-calendar-read.md) · GitLab [#15](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/15)
> **Epic:** E1 — Auth and Calendar Foundation · **Branch:** `feature/E1-auth-and-calendar-foundation`
> **Completed:** 2026-07-09 · **Status:** ✅ Done

## The task / issue
Let a user connect an Outlook/Microsoft 365 account (Entra ID OAuth) and read
their calendar events, alongside the existing Google integration.

## What we found
No Microsoft integration existed at all — only Google.

## How we solved it
- **`app/integrations/microsoft/auth.py`** — Entra ID authorization-code flow
  with PKCE + state, `build_authorization_url`/`exchange_code`, incremental
  consent support (connect one service's scopes without re-granting others).
- **`app/integrations/microsoft/graph_client.py`** — a thin Graph API client
  with a 10-second timeout and a circuit breaker so a slow/down Graph endpoint
  degrades instead of hanging a request.
- **`app/integrations/microsoft/calendar_connector.py`** — read-only event
  listing, normalized to the same shape the Google connector returns.
- **`app/auth/routes.py`** — `login_microsoft`/`microsoft_oauth_callback`
  routes, storing the connection as a `ConnectedAccount` (provider="microsoft").
- (The Microsoft package grew well beyond this story's original scope over
  later work — mail/contacts/todo/onenote connectors — but the calendar-read
  path this story asked for was the first piece built.)

## Acceptance criteria — result
- [x] PKCE + state on the Microsoft auth URL → covered in `test_microsoft_oauth.py`
- [x] Callback exchanges the code and stores a `ConnectedAccount` → same file
- [x] Calendar read returns event metadata only (read-only) → same file
- [x] Graph calls have a 10s timeout + circuit breaker → same file

## Tests
`backend/tests/test_microsoft_oauth.py` — PKCE/state, callback + account
storage, read-only event metadata, timeout/circuit-breaker behavior, all
passing.

## Notes / follow-ups
- Later stories (outside this ticket) extended the Microsoft package with
  mail, contacts, tasks, and OneNote connectors, plus incremental delta sync.
