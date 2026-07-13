# US-E1-API-2 · Harden Google OAuth & mobile token exchange

> **Epic:** [E1 — Auth & Calendar Foundation](README.md) · **Priority** P0 · **Status** ✅ Implemented
> **Ticket spec:** [`../../../docs/epics/E1-02-harden-google-oauth-and-mobile-token-exchange.md`](../../../docs/epics/E1-02-harden-google-oauth-and-mobile-token-exchange.md)
> **Auth / base URL:** see [epic README](README.md#how-to-run--authenticate-shared-by-all-e1-tickets)

---

## 1. What we built

This was a **hardening/verification pass** — the Google flow already existed (from E0). We tightened one default and added tests that *prove* the security properties, rather than rebuilding anything.

- **Rate limit tightened:** `OAUTH_RATE_LIMIT` default `20 → 5` per minute per IP (NFR), documented in `backend/.env.example`. Still env-overridable.
- **Verified & test-locked:** PKCE **S256** on every authorization URL, the PKCE verifier lives only inside the encrypted `state` (never in the URL), the client secret never appears in any client-facing response, and `state` rejects forged/expired payloads.

The endpoints are unchanged:

| Method & path | Purpose |
|---------------|---------|
| `GET /api/auth/login/google` | Returns the Google consent URL (`{"authorization_url"}`). |
| `GET /api/google/oauth/callback` | Browser redirect URI (sign-in or connect). |
| `POST /api/auth/google/mobile` | Exchange a native Google `id_token` for a session. |

---

## 2. How to pass the parameters

### `GET /api/auth/login/google`
| Param | In | Required | Notes |
|-------|----|----------|-------|
| `return_to` | query | — | Optional allow-listed client URL to redirect back to (mobile/web). Rejected with `400 invalid_return_to` if the origin isn't allowed. |

### `POST /api/auth/google/mobile`
| Field | Type | Required | Notes |
|-------|------|----------|-------|
| `id_token` | string | ✅ | The Google-signed ID token from the native Google Sign-In SDK. |

### `GET /api/google/oauth/callback`
Google supplies `code` and `state` as query params — the client doesn't build these.

---

## 3. How to send requests

```bash
# 1) Get the consent URL, then open it in a browser
curl -s http://localhost:5000/api/auth/login/google
# → {"authorization_url":"https://accounts.google.com/o/oauth2/v2/auth?...code_challenge_method=S256..."}

# 2) Native app: exchange a Google id_token for an app session
curl -s -X POST http://localhost:5000/api/auth/google/mobile \
  -H "Content-Type: application/json" -d '{"id_token":"<google-id-token>"}'

# Confirm the 5/min limit (6th call within a minute → 429)
for i in $(seq 1 6); do curl -s -o /dev/null -w "%{http_code}\n" http://localhost:5000/api/auth/login/google; done
```

---

## 4. How to see the response (output)

```json
// GET /api/auth/login/google → 200
{ "authorization_url": "https://accounts.google.com/o/oauth2/v2/auth?client_id=…&code_challenge=…&code_challenge_method=S256&state=…" }

// POST /api/auth/google/mobile → 200
{ "token": "eyJhbGci…", "user": { "id": "…", "email": "user@gmail.com" }, "created": true }
```

| Situation | HTTP | `error` |
|-----------|------|---------|
| OAuth not configured | 503 | `oauth_not_configured` |
| `return_to` origin not allowed | 400 | `invalid_return_to` |
| Missing/invalid `id_token` | 400 / 401 | `invalid_request` / `invalid_id_token` |
| > 5 requests/min/IP | 429 | (rate limited) |
| Callback with forged/expired `state` | 302 | redirect `?auth_error=invalid_state` |

---

## 5. How to connect this API

- **Browser sign-in:** redirect the user to `authorization_url`; after consent the callback sets the session cookie and redirects to `/dashboard`. With `return_to`, it redirects to your client with `?token=…`.
- **Native sign-in:** run the Google SDK, POST the `id_token` to `/api/auth/google/mobile`, store the returned `token` as a Bearer credential.
- **Security guarantees you can rely on:** PKCE S256, unforgeable/expiring `state`, and the client secret confined to the server — all now covered by tests.

#### Frontend integration (this repo's web app)

The React SPA is cookie-based (`credentials: "include"`), so the browser never handles the token — it just follows the redirect and the session cookie does the rest. The whole "Continue with Google" button is two steps:

```tsx
// src/auth/useAuth.tsx — fetch the consent URL, then hand off to Google
async function loginWithGoogle() {
  const { authorization_url } = await api.get<{ authorization_url: string }>(
    "/api/auth/login/google",
  );
  return authorization_url;
}

// src/pages/Landing.tsx — on click, redirect the whole tab to Google
async function handleGoogleSignIn() {
  const url = await loginWithGoogle();
  window.location.href = url;                 // Google consent → callback → /dashboard
}
```

After the callback sets the cookie, `useAuth` calls `GET /api/auth/me` on load to hydrate `user`; a truthy `user` routes `/` → `/dashboard`. No token is read or stored in JavaScript. (For a **native** app instead, skip the redirect: get the `id_token` from the Google SDK, `POST /api/auth/google/mobile`, and send the returned `token` as `Authorization: Bearer …`.)

### Acceptance criteria — verified (`tests/test_oauth.py`, +4 tests)
- ✅ `test_authorization_url_uses_pkce_s256` · ✅ `test_authorization_url_never_exposes_client_secret`
- ✅ `test_state_rejects_forged_or_expired_payload` · ✅ `test_oauth_rate_limit_enforced_at_5_per_minute`
- ✅ Existing sign-in / mobile / connect / session-mismatch tests still green.

**Re-verified 2026-07-11** (after the E1 Microsoft sign-in and E1-01 cookie changes): all 16 `test_oauth.py` tests pass, and a live `GET /api/auth/login/google` returns `code_challenge_method=S256`, a `code_challenge` and `state`, and **no** `client_secret`. Mobile token exchange verification is genuine — `verify_id_token` uses Google's `verify_oauth2_token` (signature + expiry + audience) plus an explicit `iss` check against `accounts.google.com`, over the allowed web/mobile client IDs.
