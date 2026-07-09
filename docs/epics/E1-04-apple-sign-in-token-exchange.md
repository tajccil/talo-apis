# US-E1-API-4 · Apple Sign-In token exchange

> **Epic:** [E1 — Auth and Calendar Foundation](E1-00-epic-auth-and-calendar-foundation.md) · Priority **P0** · Due **2026-07-25**  
> **Milestone:** Phase 2 — W3 Apple + Brief v1 · GitLab [#16](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/16)  
> **Branch:** `feature/E1-auth-and-calendar-foundation`  
> **Status:** ⬜ Todo

#### User story
**AS A** iOS user
**I WANT** to sign in with Apple
**SO THAT** I can authenticate with Apple ID

#### Acceptance criteria
- Given Apple identity token when POST /api/auth/apple/mobile then valid session
- Given an invalid/expired Apple identity token then 401 with a structured error, no session issued
- Given an Apple sign-in for an email already registered via Google/password then link or reject consistently with the existing account-conflict behavior established in US-E1-API-1

#### Context
Third auth provider (after email/password and Google), iOS-only per platform constraint (native story `US-E1-NAT-4` hides the option on Android). Blocked on Apple Developer credentials (Credential Blockers table, needed by W3).

#### Current codebase state
- No Apple Sign-In code exists anywhere in the repo. `models/user.py::User` will need the same treatment as Microsoft/Google — either a generic multi-provider identity model or an `apple_subject_id` field; check whether `US-E1-API-1`'s password work already introduced a more provider-agnostic `User` shape (it adds `password_hash` etc.) and follow that same field-addition pattern rather than inventing a new identity scheme.
- `backend/app/auth/session.py::issue_session_token`/`login_required` are provider-agnostic already — reuse unchanged.
- Apple's identity token is a signed JWT from Apple's own keys (not an OAuth code-exchange flow like Google/Microsoft) — this is architecturally different from the existing connectors, don't force-fit the `integrations/google/auth.py` pattern; this is closer to "verify a JWT signature against Apple's public JWKS" than "exchange a code."

#### Scope
- In scope: `POST /api/auth/apple/mobile` accepting `{"identity_token": "..."}` from the native `expo-apple-authentication` flow, verifying the token against Apple's public keys, creating/matching a `User`, issuing a session.
- Out of scope: Apple Calendar/EventKit sync (that's `US-E1-API-6`, a separate iOS-only story), web-based Sign in with Apple (native mobile only per the story).

#### Technical approach
- New `backend/app/auth/apple_auth.py`: `verify_apple_identity_token(token) -> dict` — fetch/cache Apple's JWKS (`https://appleid.apple.com/auth/keys`), verify signature + `aud` (matches your Apple `client_id`) + `iss`/`exp`, return decoded claims (`sub`, `email`).
- `backend/app/auth/routes.py`: `POST /api/auth/apple/mobile` — verify token, find-or-create `User` by Apple `sub`, issue session via existing `issue_session_token`.
- Config: `APPLE_CLIENT_ID` (Services ID or bundle ID depending on native flow) in `app/config.py` + `.env.example`.

#### Test plan
New `backend/tests/test_apple_auth.py`:
- `test_apple_mobile_login_creates_user_and_session` (mock JWKS verification to avoid live network in tests)
- `test_apple_mobile_login_rejects_invalid_token`
- `test_apple_mobile_login_matches_existing_user_by_email` (account-conflict/link behavior)

#### Manual verification
```bash
curl -X POST http://localhost:5000/api/auth/apple/mobile \
  -H "Content-Type: application/json" -d '{"identity_token":"<real token from device>"}'
### Expect: 200 with session token
```
Requires a real device/Apple Developer setup to generate a valid identity token — full verification once Apple Developer credentials land.

#### Definition of done
- [ ] All acceptance criteria pass (automated tests using mocked JWKS)
- [ ] `API_DOCUMENTATION.md` updated
- [ ] No P0/P1 bugs open
- [ ] MR targets `stage`, branch `feature/16-apple-signin-token-exchange`

#### Dependencies
- Blocked by: Apple Developer credentials (needed by W3)
- Blocks: talo-native#16 (Apple Sign-In iOS only)

#### Details
| Field | Value |
|-------|-------|
| Epic | E1 — Auth and Calendar Foundation |
| Repo | talo-apis |
| Week | W3 |
| Deadline | 2026-07-25 |
| Dependencies | Apple Developer credentials |
| Deliverables | POST /api/auth/apple/mobile |

#### Development workflow (CAT 10)
- Branch: `feature/<issue-iid>-<short-slug>` (use GitLab issue IID after creation)
- MR target: `stage` (requires approver review per CortexCraft CI/CD standard)
- Definition of done: all acceptance criteria pass; no P0/P1 bugs

#### Standards applicable
- [ ] CAT 02 (auth)

---
_Assigned by **tajccil** per Phase 2 plan. Source: `talo/epics-and-stories.csv`._

---

## Definition of Done (local workflow)

- [ ] Implementation complete
- [ ] All acceptance criteria above verified
- [ ] Tests written and passing (all test cases green)
- [ ] Committed on branch `feature/E1-auth-and-calendar-foundation` and pushed to GitLab
- [ ] Ticket [#16](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/16) status updated

