# US-E1-API-3 · Microsoft OAuth & Graph calendar read

> **Epic:** [E1 — Auth & Calendar Foundation](README.md) · **Priority** P0 · **Status** ✅ Implemented (credential-blocked for live use)
> **Ticket spec:** [`../../../docs/epics/E1-03-microsoft-oauth-and-graph-calendar-read.md`](../../../docs/epics/E1-03-microsoft-oauth-and-graph-calendar-read.md)
> **Auth / base URL:** see [epic README](README.md#how-to-run--authenticate-shared-by-all-e1-tickets)

---

## 1. What we built

A second calendar provider: a signed-in user can **connect their Outlook calendar read-only**, and those events flow into the unified feed (E1-05). The OAuth flow mirrors Google's security posture (PKCE S256, encrypted TTL state, server-side secret) and every Microsoft Graph call is wrapped in a **10-second-timeout circuit breaker** so a slow Graph never hangs a request.

| Method & path | Auth | Purpose |
|---------------|------|---------|
| `GET /api/auth/login/microsoft` | **Yes** | Returns the Microsoft consent URL to connect Outlook. |
| `GET /api/microsoft/oauth/callback` | No | Microsoft redirect URI: validates `state`, exchanges the code, stores the connection. |

New code: `backend/app/integrations/microsoft/{auth.py,calendar_connector.py}` (mirrors the `google/` package), the reusable `backend/app/integrations/core/circuit_breaker.py`, and `MICROSOFT_OAUTH_*` config. Tokens are stored encrypted via the existing `token_manager` (`provider="microsoft"`); the `Calendars.Read` scope makes it read-only.

> **Credential blocker:** needs an Azure AD / Entra app registration (`MICROSOFT_OAUTH_CLIENT_ID/SECRET`, `MICROSOFT_TENANT_ID`). Without it, `GET /api/auth/login/microsoft` returns `503 oauth_not_configured`. All logic is verified with mocked HTTP.

---

## 2. How to pass the parameters

### `GET /api/auth/login/microsoft` (requires a session)
| Param | In | Required | Notes |
|-------|----|----------|-------|
| `return_to` | query | — | Optional allow-listed client URL to return to after connecting. |

### `GET /api/microsoft/oauth/callback`
Microsoft supplies `code` and `state` — you don't build these. The endpoint reads the user from the (unforgeable, encrypted) `state`.

### Server config (env)
`MICROSOFT_OAUTH_CLIENT_ID`, `MICROSOFT_OAUTH_CLIENT_SECRET`, `MICROSOFT_TENANT_ID` (`common` or a specific tenant), `MICROSOFT_OAUTH_REDIRECT_URI` (register verbatim in Azure).

---

## 3. How to send requests

```bash
# Signed-in user starts the Outlook connect flow
curl -s http://localhost:5000/api/auth/login/microsoft \
  -H "Authorization: Bearer $TOKEN"
# → {"authorization_url":"https://login.microsoftonline.com/common/oauth2/v2.0/authorize?...S256..."}
# Open that URL; after consent Microsoft redirects to /api/microsoft/oauth/callback,
# which stores the connection and redirects to the app with ?connected=microsoft
```

```js
// Kick off the connect flow from the app
const { authorization_url } = await api.get("/api/auth/login/microsoft"); // with credentials/Bearer
window.location.href = authorization_url;
```

Once connected, Outlook events appear automatically in `GET /api/calendar/events` (see [E1-05](E1-05-calendar-aggregator.md)) with `"provider":"microsoft"`.

---

## 4. How to see the response (output)

```json
// GET /api/auth/login/microsoft → 200
{ "authorization_url": "https://login.microsoftonline.com/common/oauth2/v2.0/authorize?client_id=…&code_challenge_method=S256&scope=…Calendars.Read&state=…" }
```

The callback is a `302` redirect (not JSON): `…/dashboard?connected=microsoft` on success, or `?connect_error=<reason>` on failure (`invalid_state`, `token_exchange_failed`, `session_mismatch`, `missing_code_or_state`).

A stored connection (internal shape, never returns the token):
```json
{ "provider": "microsoft", "provider_account_id": "<entra-oid>", "granted_scopes": ["https://graph.microsoft.com/Calendars.Read", …], "connection_status": "active" }
```

| Situation | HTTP | `error` |
|-----------|------|---------|
| Not signed in | 401 | `unauthorized` |
| Microsoft config missing | 503 | `oauth_not_configured` |
| Forged/expired `state` (callback) | 302 | `?connect_error=invalid_state` |
| Graph timeout / failure (on read) | 502 | `upstream_service_error` |

---

## 5. How to connect this API

1. **Configure** the Azure app + env vars (credential blocker); confirm `GET /api/auth/login/microsoft` returns a URL, not `503`.
2. **Connect:** the signed-in app opens `authorization_url`; Microsoft calls the callback, which stores the read-only connection.
3. **Consume:** call `GET /api/calendar/events` — Outlook events merge in with `provider:"microsoft"`. You never call Graph directly; the backend refreshes tokens and enforces the 10s breaker.
4. **Resilience:** if Graph is slow/down, the aggregator drops just that provider and still returns the rest (never a total failure).

### Acceptance criteria — verified (`tests/test_microsoft_oauth.py`, 7 mocked tests)
- ✅ login redirects with PKCE **S256** + `state` · ✅ callback validates state and stores the connected account (refresh token encrypted)
- ✅ list events returns read-only metadata (unified shape) · ✅ Graph call bounded at **10s** and fails gracefully (no hang)
- ✅ missing-config → 503 · ✅ forged state → `connect_error=invalid_state`
