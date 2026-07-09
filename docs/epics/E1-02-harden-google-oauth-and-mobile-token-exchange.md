# US-E1-API-2 · Harden Google OAuth and mobile token exchange

> **Epic:** [E1 — Auth and Calendar Foundation](E1-00-epic-auth-and-calendar-foundation.md) · Priority **P0** · Due **2026-07-11**  
> **Milestone:** Phase 2 — W1 Foundation · GitLab [#14](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/14)  
> **Branch:** `feature/E1-auth-and-calendar-foundation`  
> **Status:** ⬜ Todo

#### User story
**AS A** user
**I WANT** to sign in with Google
**SO THAT** calendar access can be linked post-signup

#### Acceptance criteria
- Given Google OAuth when login completes then user record and session created
- Given mobile id_token when POST /api/auth/google/mobile then valid session
- Given OAuth flow when initiated then PKCE S256 code_challenge used
- Given OAuth callback when received then state parameter validated
- Given token exchange when performed then server-side only no client_secret in native
- Given the auth rate limit config when auth endpoints are called then 5 req/min/IP is enforced (per NFR, tighter than current default)

#### Context
Most of this AC set is **already implemented** — this is a hardening/verification pass, not greenfield work, so don't rebuild what exists.

#### Current codebase state
- `backend/app/integrations/google/auth.py` already does PKCE S256 (`_pkce_pair`, `build_authorization_url`) and Fernet-encrypted, TTL-bounded `state` (`create_state`/`read_state`) carrying the PKCE verifier server-side only — no client_secret ever reaches `talo-native`.
- `backend/app/auth/routes.py::google_mobile_signin` (`POST /api/auth/google/mobile`) already verifies id_token and issues a session; `login_google`/`oauth_callback` already implement the browser flow.
- `backend/tests/test_oauth.py` (195 lines) already covers state validation, missing config, mobile id_token success/failure, connect flow, session-mismatch — but **no test explicitly asserts PKCE S256 challenge method** or that `client_secret` never appears in any URL/response sent to the client.
- `app/config.py::OAUTH_RATE_LIMIT` defaults to `"20 per minute"` — the epic's Non-Functional Requirements specify **5 req/min/IP** for auth endpoints; current default is looser than spec.
- Verified: `talo-native` has zero references to any Google client secret (`grep` confirms only a comment warning against misusing the Android client id as `webClientId`).

#### Scope
- In: tighten `OAUTH_RATE_LIMIT` default to `"5 per minute"`, add explicit tests for PKCE S256 + no-secret-leakage, verify/document the existing flow satisfies each AC.
- Out: Microsoft/Apple (separate stories), changing the OAuth UX.

#### Technical approach
- `app/config.py`: change `OAUTH_RATE_LIMIT = os.getenv("OAUTH_RATE_LIMIT", "5 per minute")` (was `"20 per minute"`) — env override still works for ops if 5/min proves too tight for legitimate multi-provider connect flows.
- No code changes needed to `integrations/google/auth.py` or `auth/routes.py` beyond verification — add tests that assert existing behavior rather than re-implementing it.
- Test PKCE by capturing the `code_challenge`/`code_challenge_method` query params from `build_authorization_url()`'s returned URL and asserting `code_challenge_method=S256` and that the challenge is the base64url SHA-256 of a verifier recoverable only from the encrypted `state` (never in the URL).
- Test no-secret-leakage: assert `GOOGLE_OAUTH_CLIENT_SECRET` never appears in `login_google`'s or `oauth_callback`'s JSON/redirect response bodies.

#### Test plan
Extend `backend/tests/test_oauth.py`:
- `test_authorization_url_uses_pkce_s256`
- `test_authorization_url_never_exposes_client_secret`
- `test_oauth_rate_limit_enforced_at_5_per_minute` (may need `RATELIMIT_ENABLED=True` override in test config)
- `test_state_rejects_forged_or_expired_payload` (if not already covered by `test_callback_invalid_state`, extend for expiry)

#### Manual verification
```bash
curl "localhost:5000/api/auth/login/google" | python3 -c "import json,sys,urllib.parse as u; d=json.load(sys.stdin); q=dict(u.parse_qsl(u.urlparse(d['authorization_url']).query)); print(q.get('code_challenge_method'))"
### Expect: S256
for i in $(seq 1 6); do curl -s -o /dev/null -w "%{http_code}\n" localhost:5000/api/auth/login/google; done
### Expect: 429 on the 6th request within a minute
```

#### Definition of done
- [ ] All acceptance criteria pass (automated tests green)
- [ ] `OAUTH_RATE_LIMIT` default tightened to 5/min; `.env.example` updated
- [ ] No P0/P1 bugs open
- [ ] MR targets `stage`, branch `feature/14-harden-google-oauth`

#### Details
| Field | Value |
|-------|-------|
| Epic | E1 — Auth and Calendar Foundation |
| Repo | talo-apis |
| Week | W1 |
| Deadline | 2026-07-11 |
| Phase 2 features | 1 |
| Dependencies | — |
| Deliverables | auth/routes.py; google auth |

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
- [ ] Ticket [#14](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/14) status updated

