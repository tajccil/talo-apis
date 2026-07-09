# US-E1-API-3 · Microsoft OAuth and Graph calendar read

> **Epic:** [E1 — Auth and Calendar Foundation](E1-00-epic-auth-and-calendar-foundation.md) · Priority **P0** · Due **2026-07-18**  
> **Milestone:** Phase 2 — W2 Profile + Microsoft · GitLab [#15](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/15)  
> **Branch:** `feature/E1-auth-and-calendar-foundation`  
> **Status:** ⬜ Todo

#### User story
**AS A** Microsoft user
**I WANT** to sign in and connect Outlook calendar read-only
**SO THAT** Outlook events appear in TALO

#### Acceptance criteria
- Given Microsoft OAuth when connect completes then Graph Calendars.Read works
- Given Outlook connected when list events then read-only metadata returned
- Given Microsoft OAuth when initiated then PKCE and state validated
- Given Graph API call when executed then circuit breaker wraps call with 10s timeout
- Given Microsoft token exchange when performed then it happens server-side only, no client_secret in native (mirrors the existing Google OAuth security posture)

#### Context
Second calendar provider after Google. Blocked on Microsoft Entra + Graph API credentials from Lucy (Credential Blockers table, needed by W2). Consumed by `US-E1-API-5` (calendar aggregator) as a second event source, and by `talo-native#15` (Microsoft sign-in UI).

#### Current codebase state
- No Microsoft integration exists anywhere in `backend/app/integrations/` — only `google/` exists today (`calendar_connector.py`, `auth.py`, `registry.py`, `schemas.py`, etc.).
- `ConnectedAccount` model (`backend/app/models/connected_account.py`) already supports multi-provider: `provider` field (currently only ever set to `"google"`), `granted_scopes`, `encrypted_refresh_token`, `connection_status`. No schema change needed — just start writing `provider="microsoft"` rows.
- `backend/app/integrations/core/crypto.py` (Fernet encryption) and `token_manager.py` are provider-agnostic in design intent but currently only called from Google code paths — reuse them for Microsoft tokens rather than writing new encryption logic.
- **If Microsoft credentials aren't available yet**: build the full OAuth flow and Graph read client against real endpoints (they're public, well-documented, and testable with a dev Azure AD app once created) — this is a credential/config blocker, not a code blocker, so don't stub logic, just document what env vars are missing in the MR.

#### Scope
- In scope: `integrations/microsoft/` package mirroring the `google/` package's shape (auth.py for OAuth URL building/token exchange/PKCE, calendar_connector.py for Graph Calendars.Read), `GET /api/auth/login/microsoft` + callback, storing tokens via existing `token_manager.py`/`crypto.py`.
- Out of scope: write access to Outlook calendar (read-only per the story), Microsoft Teams/Mail/other Graph scopes beyond `Calendars.Read`.

#### Technical approach
- New `backend/app/integrations/microsoft/auth.py`: `build_authorization_url()` (PKCE S256, `state` param for CSRF, mirrors `google/auth.py::build_authorization_url`), `exchange_code()`, `read_state()`.
- New `backend/app/integrations/microsoft/calendar_connector.py`: `list_events(account, start, end)` calling Microsoft Graph `GET /me/calendarview` with the stored access token, wrapped in a 10s-timeout + simple retry/circuit-breaker (a local wrapper is fine — no shared circuit-breaker framework exists yet, don't build one here either, just replicate whatever minimal pattern this story introduces so `US-E7-API-1` can reuse it).
- New routes in `backend/app/auth/routes.py` (or a new `microsoft_oauth_bp` mirroring `google_oauth_bp`): `GET /api/auth/login/microsoft`, `GET /api/microsoft/oauth/callback`.
- Config: `MICROSOFT_OAUTH_CLIENT_ID`, `MICROSOFT_OAUTH_CLIENT_SECRET`, `MICROSOFT_TENANT_ID` in `app/config.py` + `.env.example`.

#### Test plan
New `backend/tests/test_microsoft_oauth.py`, mocking the Graph HTTP calls (no real network in tests):
- `test_microsoft_login_redirects_with_pkce_and_state`
- `test_microsoft_callback_validates_state_and_stores_connected_account`
- `test_list_events_returns_read_only_metadata`
- `test_graph_call_times_out_after_10s` (mock a hanging response, assert the wrapper raises/returns gracefully instead of hanging)

#### Manual verification
```bash
curl -H "Authorization: Bearer $TOKEN" http://localhost:5000/api/auth/login/microsoft
### Expect: redirect URL with PKCE code_challenge and state params
```
Full OAuth round-trip requires a real Microsoft Entra app registration — verify manually once Lucy's credentials land.

#### Definition of done
- [ ] All acceptance criteria pass (automated tests green, using mocked Graph responses)
- [ ] `API_DOCUMENTATION.md` updated with new endpoints
- [ ] `.env.example` documents Microsoft credential vars
- [ ] No P0/P1 bugs open
- [ ] MR targets `stage`, branch `feature/15-microsoft-oauth-graph-calendar`

#### Dependencies
- Blocked by: Microsoft Entra + Graph credentials (Lucy, needed by W2)
- Blocks: US-E1-API-5 (calendar aggregator), talo-native#15 (Microsoft sign-in UI)

#### Details
| Field | Value |
|-------|-------|
| Epic | E1 — Auth and Calendar Foundation |
| Repo | talo-apis |
| Week | W2 |
| Deadline | 2026-07-18 |
| Dependencies | Lucy Microsoft credentials |
| Deliverables | integrations/microsoft/; GET /api/auth/login/microsoft |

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
- [ ] Ticket [#15](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/15) status updated

