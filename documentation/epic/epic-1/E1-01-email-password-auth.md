# US-E1-API-1 · Email / password registration & login

> **Epic:** [E1 — Auth & Calendar Foundation](README.md) · **Priority** P0 · **Status** ✅ Done — API + web login form (2026-07-11)
> **Ticket spec:** [`../../../docs/epics/E1-01-email-password-registration-and-login.md`](../../../docs/epics/E1-01-email-password-registration-and-login.md)
> **Auth / base URL:** see [epic README](README.md#how-to-run--authenticate-shared-by-all-e1-tickets)

---

## 1. What we built

A first-class **email + password** identity path, so a user can use TALO without any OAuth provider. Security per CAT 02: **Argon2id** hashing, **HIBP** breach rejection, brute-force **lockout**, and a **5 req/min/IP** rate limit.

Four new public endpoints on the existing `auth` blueprint:

| Method & path | Purpose |
|---------------|---------|
| `POST /api/auth/register` | Create an account, return a session token. |
| `POST /api/auth/login` | Verify credentials, return a session token. |
| `POST /api/auth/forgot-password` | Trigger a reset link (always `200`; no user enumeration). |
| `POST /api/auth/reset-password` | Consume a single-use token, set a new password. |

Supporting changes: `User` gained `password_hash`, `failed_login_attempts`, `last_failed_login_at`, `locked_until`, `password_reset_token_hash`, `password_reset_expires_at`; `google_subject_id`/`apple_subject_id` became optional (sparse-unique) so `email` is the always-present key. Logic lives in `backend/app/auth/password_service.py`; `argon2-cffi` is pinned.

> **Email delivery is stubbed** — no provider exists yet, so the reset link is written to the server log (`send_password_reset_email`). Flagged as a follow-up.

### Web sign-in (2026-07-11)

The landing / OAuth page now offers **all three** identity paths in one place: **Continue with Google**, **Continue with Microsoft**, and an **email + password** form (toggle between *Log in* and *Create account*). The frontend is cookie-based, so `register` and `login` now **set the httpOnly session cookie** on their responses (in addition to returning the Bearer `token` for API/mobile clients) — the browser SPA authenticates purely by cookie afterward, no token handling in JavaScript. Frontend wiring: `Landing.tsx` (form), `useAuth.tsx` (`loginWithPassword` / `registerWithPassword`). Backend error slugs are surfaced as friendly copy, and `account_exists_use_oauth` routes the user to the Google/Microsoft buttons instead of dead-ending.

---

## 2. How to pass the parameters

All four take a JSON body (`Content-Type: application/json`).

### `POST /api/auth/register`
| Field | Type | Required | Rules |
|-------|------|----------|-------|
| `email` | string | ✅ | Valid email, unique. |
| `password` | string | ✅ | **≥ 12 chars**; rejected if found in the HIBP breach corpus. |
| `display_name` | string | — | Defaults to the email's local part. |

### `POST /api/auth/login`
| Field | Type | Required |
|-------|------|----------|
| `email` | string | ✅ |
| `password` | string | ✅ |

### `POST /api/auth/forgot-password`
| Field | Type | Required |
|-------|------|----------|
| `email` | string | ✅ |

### `POST /api/auth/reset-password`
| Field | Type | Required | Rules |
|-------|------|----------|-------|
| `token` | string | ✅ | The single-use token from the reset link (30-min TTL). |
| `new_password` | string | ✅ | Same rules as `register`. |

---

## 3. How to send requests

```bash
# Register → 201 with a session token
curl -s -X POST http://localhost:5000/api/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email":"parent@example.com","password":"correcthorsebattery"}'

# Login → 200 with a session token
curl -s -X POST http://localhost:5000/api/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email":"parent@example.com","password":"correcthorsebattery"}'

# Forgot password → always 200 (link is logged server-side for now)
curl -s -X POST http://localhost:5000/api/auth/forgot-password \
  -H "Content-Type: application/json" -d '{"email":"parent@example.com"}'

# Reset password → 200
curl -s -X POST http://localhost:5000/api/auth/reset-password \
  -H "Content-Type: application/json" \
  -d '{"token":"<token-from-link>","new_password":"anewlongpassword1"}'
```

```js
const res = await fetch("http://localhost:5000/api/auth/login", {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ email, password }),
});
const { token, user } = await res.json();   // store `token`, send as Bearer
```

---

## 4. How to see the response (output)

### Register / Login — success
```json
// register → 201 ; login → 200
{ "token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9…", "user": { "id": "…", "email": "parent@example.com", "display_name": "parent" }, "created": true }
```
`user` never contains the password hash. Send `token` as `Authorization: Bearer <token>` on subsequent calls.

### Forgot / Reset
```json
// forgot-password → 200 (identical whether or not the email exists)
{ "ok": true, "message": "If an account exists for that email, a reset link has been sent." }
// reset-password → 200
{ "ok": true, "message": "Your password has been updated." }
```

### Errors
| Situation | HTTP | `error` |
|-----------|------|---------|
| Password < 12 chars | 400 | `weak_password` |
| Password in HIBP corpus | 400 | `breached_password` |
| Email already used (password account) | 409 | `email_taken` |
| Email belongs to a Google/Apple account | 409 | `account_exists_use_oauth` |
| Wrong email/password | 401 | `invalid_credentials` |
| Login to a Google/Apple-only account | 409 | `account_exists_use_oauth` |
| 5 failures within 15 min | 423 | `account_locked` (locked 15 min) |
| Reset token invalid/expired/used | 400 | `invalid_or_expired_token` |
| > 5 requests/min/IP | 429 | (rate limited) |

---

## 5. How to connect this API

1. **Register or log in** → capture `token`.
2. Send `Authorization: Bearer <token>` on every protected call (or rely on the session cookie in a browser).
3. **Handle the cross-provider case:** if `register`/`login` returns `409 account_exists_use_oauth`, route the user to Google/Apple sign-in instead.
4. **Lockout UX:** on `423 account_locked`, show "try again in ~15 minutes"; on `429`, back off.
5. **Password reset:** call `forgot-password` (always succeeds), then `reset-password` with the token from the emailed link — until an email provider is wired, grab the link from the backend logs.

### Acceptance criteria — verified (`tests/test_password_auth_api.py`, 14 tests)
- ✅ register/login issue a session · ✅ Argon2id hashing · ✅ HIBP rejection · ✅ short-password rejection
- ✅ 5-failure lockout + unlock after window · ✅ single-use, expiring reset token · ✅ 5/min rate limit → 429
- ✅ Google-only account conflict on both register and login · ✅ no user enumeration on forgot-password
- ✅ register **and** login set the httpOnly session cookie · ✅ that cookie alone authorises `/api/auth/me` (browser SPA path)

Verified live (2026-07-11): register → `201` + `Set-Cookie: gah_session=… HttpOnly`; the cookie alone authenticates `/me`; wrong password → `401 invalid_credentials`; short/breached password → `400`. Full backend suite: **388 passed**.
