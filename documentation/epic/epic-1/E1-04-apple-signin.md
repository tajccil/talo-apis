# US-E1-API-4 · Apple Sign-In token exchange

> **Epic:** [E1 — Auth & Calendar Foundation](README.md) · **Priority** P0 · **Status** ✅ Implemented (credential-blocked for live use)
> **Ticket spec:** [`../../../docs/epics/E1-04-apple-sign-in-token-exchange.md`](../../../docs/epics/E1-04-apple-sign-in-token-exchange.md)
> **Auth / base URL:** see [epic README](README.md#how-to-run--authenticate-shared-by-all-e1-tickets)

---

## 1. What we built

A third sign-in path for iOS users. Unlike Google/Microsoft this is **not** an OAuth code exchange — the iOS app (`expo-apple-authentication`) hands us a signed **identity token**, and the backend verifies it against **Apple's public JWKS**, then issues an app session.

| Method & path | Auth | Purpose |
|---------------|------|---------|
| `POST /api/auth/apple/mobile` | No | Verify the Apple identity token, find-or-create the user, return a session. |

New code: `backend/app/auth/apple_auth.py` (`verify_apple_identity_token` — RS256 verify against cached Apple JWKS, checks `aud == APPLE_CLIENT_ID`, `iss`, `exp`) and the route. Uses the `apple_subject_id` field added to `User` in E1-01.

**Cross-provider behavior (consistent with E1-01):** if the verified Apple email already belongs to a Google/password account, Apple is **linked** to that account rather than creating a duplicate or crashing on the unique-email index. Apple only sends the email on first authorization, so later logins match by `sub` alone.

> **Credential blocker:** needs an Apple Developer Services ID (`APPLE_CLIENT_ID`). Without it the route returns `503 apple_not_configured`. Verification is tested with mocked JWKS.

---

## 2. How to pass the parameters

### `POST /api/auth/apple/mobile`
| Field | Type | Required | Notes |
|-------|------|----------|-------|
| `identity_token` | string | ✅ | The JWT from `expo-apple-authentication` on the device. |

Server config: `APPLE_CLIENT_ID` — the Services ID / bundle id used as the token's `aud`.

---

## 3. How to send requests

```bash
curl -s -X POST http://localhost:5000/api/auth/apple/mobile \
  -H "Content-Type: application/json" \
  -d '{"identity_token":"<identity-token-from-device>"}'
```

```js
// React Native / Expo
import * as AppleAuthentication from "expo-apple-authentication";
const cred = await AppleAuthentication.signInAsync({
  requestedScopes: [AppleAuthentication.AppleAuthenticationScope.EMAIL],
});
const res = await fetch("http://localhost:5000/api/auth/apple/mobile", {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ identity_token: cred.identityToken }),
});
const { token, user } = await res.json();   // store `token` as Bearer
```

---

## 4. How to see the response (output)

```json
// POST /api/auth/apple/mobile → 200
{ "token": "eyJhbGci…", "user": { "id": "…", "email": "user@icloud.com" }, "created": true }
```
`created` is `false` when the user already existed (matched by `apple_subject_id`, or linked by email).

| Situation | HTTP | `error` |
|-----------|------|---------|
| Missing `identity_token` | 400 | `invalid_request` |
| Token fails verification (bad sig / aud / exp) | 401 | `invalid_identity_token` |
| Apple not configured | 503 | `apple_not_configured` |

---

## 5. How to connect this API

1. **Configure** `APPLE_CLIENT_ID` (credential blocker).
2. On the device, run the Apple Sign-In flow, then POST `identity_token` here.
3. Store the returned `token` and send it as `Authorization: Bearer <token>` on all subsequent calls.
4. **Repeat logins:** Apple omits the email after the first sign-in — that's expected; the backend matches by `sub` and still issues a session.
5. **Account linking is automatic** — a user who first used Google/password and later signs in with Apple (same verified email) keeps one account.

### Acceptance criteria — verified (`tests/test_apple_auth.py`, 6 mocked tests)
- ✅ valid token creates user + session · ✅ invalid token → 401, no user created
- ✅ existing-email account is linked (no duplicate) · ✅ returning login without email still works
- ✅ missing token → 400 · ✅ not-configured → 503
