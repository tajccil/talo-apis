# Google Automation Hub — Frontend API Guide

A complete reference for every REST endpoint, written for a frontend developer
connecting a React (or any JS/TS) app to this Flask backend.

> **Testing this API by hand?** See
> [`docs/SWAGGER_TESTING_GUIDE.md`](docs/SWAGGER_TESTING_GUIDE.md) — how to open
> the interactive Swagger UI, get a bearer token, and exercise any endpoint
> (worked example: the account erasure endpoint).

---

## Table of Contents

1. [Project Overview](#1-project-overview)
2. [Setup & Base URL](#2-setup--base-url)
3. [API Client (copy-paste ready)](#3-api-client-copy-paste-ready)
4. [Authentication System](#4-authentication-system)
5. [Auth APIs](#5-auth-apis)
6. [Connection APIs](#6-connection-apis)
7. [Automation APIs — Chat Flow](#7-automation-apis--chat-flow)
8. [Automation APIs — Direct Execute/Approve](#8-automation-apis--direct-executeapprove)
9. [Workflow APIs](#9-workflow-apis)
10. [Maps APIs](#10-maps-apis)
11. [Audit Log API](#11-audit-log-api)
12. [Chat APIs](#12-chat-apis)
13. [All Tool Names Reference](#13-all-tool-names-reference)
14. [Error Reference](#14-error-reference)
15. [Complete Application Wiring Guide](#15-complete-application-wiring-guide)
16. [Auth & Calendar (Epic E1)](#16-auth--calendar-epic-e1)
17. [Daily Brief (Epic E3)](#17-daily-brief-epic-e3)
18. [Async Jobs API](#18-async-jobs-api)
19. [Orchestrator API (Multi-Task)](#19-orchestrator-api-multi-task)
20. [Location API](#20-location-api)
21. [Memory API](#21-memory-api)
22. [Profile API](#22-profile-api)
23. [Family Members API](#23-family-members-api)
24. [Account Erasure API](#24-account-erasure-api)
27. [Voice APIs (Epic E6)](#27-voice-apis-epic-e6)

> **Every endpoint requires an authenticated session unless explicitly marked
> "Auth required: No".** The only unauthenticated endpoints are the sign-in
> entry points in §5 (register, login, password reset, OAuth start/callback),
> and they are all rate-limited. All data is scoped to the current user — a
> caller can only ever see or mutate their own records.
>
> **Developer/introspection endpoints** (not part of the product API) are
> environment-gated by `ENABLE_API_DOCS=true` (disable in production):
> - `GET /api/openapi.json` — the OpenAPI 3.1 spec, **derived from `app.url_map`
>   at request time**, so every registered route is included automatically (no
>   manual list to maintain).
> - `GET /api/docs` and `GET /api/swagger` — the interactive Swagger UI (call any
>   endpoint from the browser; **Authorize** with a JWT for `auth` routes).
> - `GET /api/developer/routes` — a flat JSON list (`method` + `path` + `auth`) of
>   every route currently mounted; the fastest way to confirm an endpoint is
>   registered.
>
> The reference SPA's `/explorer` page fetches `/api/openapi.json` and renders the
> same live set, so a newly-added blueprint shows up in Swagger **and** the
> Explorer with no manual configuration. The HTML `GET /api/dev/login` helper is
> served only when `ENABLE_DEV_LOGIN_PAGE=true` (off by default).

---

## 1. Project Overview

This backend is a Google Automation Hub. It lets signed-in users:

- Connect Google services (Gmail, Calendar, Tasks, Contacts, Meet, Maps, Weather)
- Type a plain-English instruction ("add a meeting tomorrow at 4pm") and have the
  backend collect any missing details, then run the action after explicit approval
- Save automations as named Workflows and run them on demand

**Key rules the frontend must respect:**

- Every **write** action (create event, send email, create task, etc.) must be
  previewed to the user and explicitly approved before anything runs.
- Auth is cookie-based. JavaScript never sees or stores the session token.
- The user must be signed in (`GET /api/auth/me`) and have the relevant Google
  service connected (`GET /api/connections`) before running automations.

---

## 2. Setup & Base URL

| Environment | Frontend | Backend |
|---|---|---|
| Development | `http://localhost:8080` | `http://localhost:5000` |

**The easy way (recommended for development):** Use Vite's built-in proxy so
all `/api/*` calls are forwarded automatically and cookies work without CORS
issues. Add this to your `vite.config.ts`:

```ts
// vite.config.ts
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 8080,
    proxy: {
      "/api": {
        target: "http://localhost:5000",
        changeOrigin: true,
      },
    },
  },
});
```

With the proxy, every API call in your frontend uses a **relative path** like
`/api/auth/me`. No need to hardcode `http://localhost:5000` anywhere.

**Without the proxy (production or other frameworks):**

```ts
const BASE_URL = "http://localhost:5000"; // or your deployed backend URL
fetch(`${BASE_URL}/api/auth/me`, { credentials: "include" });
```

---

## 3. API Client (copy-paste ready)

Create `src/api/client.ts`. This thin wrapper handles cookies, JSON parsing,
and errors in one place. Use it everywhere instead of calling `fetch` directly.

```ts
// src/api/client.ts

export interface ApiError {
  error: string;
  message?: string;
  [key: string]: unknown;
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, {
      method,
      credentials: "include",          // always send the session cookie
      headers: body ? { "Content-Type": "application/json" } : undefined,
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw Object.assign(new Error("Backend is not reachable. Is Flask running on port 5000?"), {
      status: 0,
      payload: { error: "backend_unreachable" },
    });
  }

  const text = await res.text();
  let data: unknown = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = { error: "non_json_response", message: "Backend returned an unexpected response." };
  }

  if (!res.ok) {
    const err = data as ApiError;
    throw Object.assign(
      new Error(err.message || err.error || `Request failed (${res.status})`),
      { status: res.status, payload: err }
    );
  }
  return data as T;
}

export const api = {
  get:   <T>(path: string)              => request<T>("GET",    path),
  post:  <T>(path: string, body?: unknown) => request<T>("POST",   path, body),
  patch: <T>(path: string, body?: unknown) => request<T>("PATCH",  path, body),
  del:   <T>(path: string)              => request<T>("DELETE", path),
};
```

**Usage examples:**

```ts
import { api } from "./api/client";

// GET
const { user } = await api.get<{ user: User }>("/api/auth/me");

// POST with body
const { workflows } = await api.get<{ workflows: Workflow[] }>("/api/automation/workflows");

// POST with body
const result = await api.post<CollectResponse>("/api/automation/collect", {
  message: "add a meeting tomorrow at 4pm",
  state: null,
});

// Error handling
try {
  await api.post("/api/automation/approve", { tool, params });
} catch (e: any) {
  console.error(e.message);   // human-readable message
  console.error(e.status);    // HTTP status code
  console.error(e.payload);   // raw JSON error body
}
```

---

## 4. Authentication System

This backend uses **httpOnly session cookies**. Here's what that means for you:

- The cookie is set by the backend after Google OAuth and sent automatically
  with every request. You never see, store, or manage it.
- Always include `credentials: "include"` in every fetch call (the `api` client
  above does this for you).
- To check if a user is logged in: call `GET /api/auth/me`. If it returns
  `401`, redirect to the login page.

**Full sign-in flow:**

```
1. User clicks "Sign in with Google"
2. Frontend calls GET /api/auth/login/google
3. Backend returns { authorization_url: "https://accounts.google.com/..." }
4. Frontend redirects browser to that URL:   window.location.href = data.authorization_url
5. Google shows the consent screen
6. Google redirects back to the backend callback (GET /api/google/oauth/callback)
7. Backend sets the session cookie and redirects frontend to /dashboard?signed_in=1
8. Frontend reads the URL param and calls GET /api/auth/me to get the user object
```

### Mobile and Expo clients (Bearer token)

React Native / Expo apps cannot rely on httpOnly cookies when calling the API
cross-origin. The backend also supports:

1. **`Authorization: Bearer <jwt>`** on all `/api/*` routes (same JWT as the
   session cookie).
2. **`return_to`** on sign-in and service connect flows so OAuth completes on
   the client origin.

**Allowed `return_to` origins** are listed in `GOOGLE_ALLOWED_ORIGINS` (same as
CORS). The full redirect URL path is allowed as long as the origin matches, e.g.
`http://localhost:8081/auth/callback`.

**Native sign-in (iOS / Android):**

```
1. App obtains a Google id_token via @react-native-google-signin
2. POST /api/auth/google/mobile  { "id_token": "..." }
3. Backend returns { "token": "<jwt>", "user": { ... } }
4. Store token in SecureStore; send Authorization: Bearer on subsequent requests
```

**Expo Web sign-in:**

```
1. GET /api/auth/login/google?return_to=http://localhost:8081/auth/callback
2. Redirect browser to authorization_url (full page navigation)
3. Backend callback redirects to return_to?token=<jwt>
4. Client stores token (localStorage), calls GET /api/auth/me with Bearer header
5. Strip token from the browser URL after /me succeeds
```

In development, Expo web can proxy `/api` through the Metro dev server
(same-origin) — mirror the Vite dashboard pattern.

**Service connect with `return_to`:**

```ts
await api.post("/api/connections/calendar/connect", {
  return_to: "http://localhost:8081/connect-apps",
});
// Redirect to authorization_url; callback returns ?connected=calendar&token=<jwt>
```

---

## 5. Auth APIs

### `GET /api/health`

Health check. Call this on app startup to verify the backend is running and
properly configured.

**Auth required:** No

**Response:**

```json
{
  "status": "ok",
  "app": "Google Automation Hub",
  "automation_enabled": true,
  "mcp_enabled": false,
  "maps_configured": true,
  "llm_assist": true,
  "missing_config": []
}
```

If `missing_config` is not empty, the backend is misconfigured (missing
`GOOGLE_OAUTH_CLIENT_ID`, etc.). Show an admin error.

**Frontend usage:**

```ts
const health = await api.get<{ status: string; missing_config: string[] }>("/api/health");
if (health.status !== "ok" || health.missing_config.length > 0) {
  showError("Backend configuration error");
}
```

---

### `POST /api/auth/register`

Create an email/password account and issue a session. The password is stored as
an Argon2id hash and checked against a breach list. On success both a bearer
`token` (for mobile/API clients) and an httpOnly session cookie (for the browser
SPA) are returned — they share the same session JWT.

**Auth required:** No · **Rate limited**

**Request:**

```json
{
  "email": "parent@example.com",
  "password": "at-least-12-characters",
  "display_name": "Alex"
}
```

> `display_name` is optional (defaults to the local part of the email).

**Response** `201 Created`**:**

```json
{
  "token": "<session-jwt>",
  "user": { "id": "…", "email": "parent@example.com", "display_name": "Alex" },
  "created": true
}
```

**Errors:**

| Status | `error` | When |
|---|---|---|
| 400 | `invalid_request` | Missing/invalid email or password |
| 400 | `weak_password` | Shorter than the minimum length |
| 400 | `breached_password` | Password appears in a known breach list |
| 409 | `email_taken` | An email/password account already exists |
| 409 | `account_exists_use_oauth` | Email belongs to a Google/Apple-only account |

---

### `POST /api/auth/login`

Verify email/password and issue a session. Repeated failures lock the account
for ~15 minutes.

**Auth required:** No · **Rate limited**

**Request:**

```json
{ "email": "parent@example.com", "password": "…" }
```

**Response** `200 OK`**:**

```json
{
  "token": "<session-jwt>",
  "user": { "id": "…", "email": "parent@example.com", "display_name": "Alex" },
  "created": false
}
```

**Errors:**

| Status | `error` | When |
|---|---|---|
| 400 | `invalid_request` | Email or password missing |
| 401 | `invalid_credentials` | Wrong email or password (no user enumeration) |
| 409 | `account_exists_use_oauth` | Account was created with Google/Apple |
| 423 | `account_locked` | Too many failed attempts |

---

### `POST /api/auth/forgot-password`

Trigger a password-reset email. **Always returns 200** and the same message
whether or not the account exists (no email enumeration).

**Auth required:** No · **Rate limited**

**Request:**

```json
{ "email": "parent@example.com" }
```

**Response** `200 OK`**:**

```json
{
  "ok": true,
  "message": "If an account exists for that email, a reset link has been sent."
}
```

The email links to `${FRONTEND_URL}/reset-password?token=…`.

---

### `POST /api/auth/reset-password`

Consume a single-use reset token and set a new password.

**Auth required:** No · **Rate limited**

**Request:**

```json
{ "token": "<token-from-email-link>", "new_password": "…" }
```

**Response** `200 OK`**:**

```json
{ "ok": true, "message": "Your password has been updated." }
```

**Errors:** `400 invalid_request` (missing fields), `400 weak_password`,
`400 breached_password`, `400 invalid_or_expired_token`. A successful reset also
clears any account lockout.

---

### `GET /api/auth/login/google`

Starts the Google sign-in flow. Returns the URL to redirect the browser to.

**Auth required:** No

**Query parameters:**

| Param | Required | Description |
|---|---|---|
| `return_to` | No | Client URL to redirect after OAuth (mobile web / Expo). Origin must be in `GOOGLE_ALLOWED_ORIGINS`. Backend appends `?token=<jwt>` or `?auth_error=...`. |

**Response:**

```json
{
  "authorization_url": "https://accounts.google.com/o/oauth2/v2/auth?..."
}
```

**Frontend usage:**

```ts
async function loginWithGoogle() {
  const data = await api.get<{ authorization_url: string }>("/api/auth/login/google");
  window.location.href = data.authorization_url; // full browser redirect
}

// Expo web example with return_to:
const returnTo = `${window.location.origin}/auth/callback`;
const data = await fetch(`/api/auth/login/google?return_to=${encodeURIComponent(returnTo)}`);
```

---

### `POST /api/auth/google/mobile`

Exchange a native Google Sign-In `id_token` for an app session JWT.

**Auth required:** No

**Request body:**

```json
{ "id_token": "<google-id-token>" }
```

**Response `200`:**

```json
{
  "token": "<jwt>",
  "user": { "id": "...", "email": "...", "display_name": "..." },
  "created": true
}
```

Store `token` securely (SecureStore on native). Send `Authorization: Bearer <token>`
on all authenticated API calls.

---

### `GET /api/google/oauth/callback`

Google redirects here after the user approves. **Do not call this manually.**
The backend handles the token exchange, creates/updates the user, sets the
session cookie, and redirects back to your frontend.

**Possible redirect targets:**

| URL | Meaning |
|---|---|
| `/dashboard?signed_in=1` | Successful sign-in |
| `/dashboard?connected=calendar` | Successful service connection |
| `/?auth_error=token_exchange_failed` | OAuth failed |
| `/dashboard?connect_error=session_mismatch` | User changed mid-flow |

**Frontend handling:**

```ts
// In your dashboard/callback page, read the URL params on mount:
const params = new URLSearchParams(window.location.search);

if (params.get("signed_in")) {
  // fetch the user and redirect to app
  const { user } = await api.get("/api/auth/me");
}

if (params.get("connected")) {
  const service = params.get("connected"); // e.g. "calendar"
  showToast(`${service} connected!`);
  refreshConnections();
}

if (params.get("auth_error") || params.get("connect_error")) {
  showError("Authentication failed. Please try again.");
}
```

---

### `GET /api/auth/me`

Returns the currently signed-in user. Use this on every page load to check
auth state.

**Auth required:** Yes (returns `401` if not signed in)

**Authentication:** httpOnly session cookie (web dashboard) **or**
`Authorization: Bearer <jwt>` (mobile / Expo clients).

**Response:**

```json
{
  "user": {
    "id": "665f1234abcd",
    "email": "user@example.com",
    "display_name": "Test User",
    "avatar_url": "https://lh3.googleusercontent.com/...",
    "created_at": "2026-06-25T10:30:00",
    "last_login_at": "2026-06-25T10:35:00"
  }
}
```

**Frontend usage — auth guard hook:**

```ts
// src/auth/useAuth.ts
import { createContext, useContext, useEffect, useState } from "react";
import { api } from "../api/client";

interface User {
  id: string;
  email: string;
  display_name: string;
  avatar_url: string;
}

interface AuthState {
  user: User | null;
  loading: boolean;
}

const AuthContext = createContext<AuthState>({ user: null, loading: true });

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [state, setState] = useState<AuthState>({ user: null, loading: true });

  useEffect(() => {
    api.get<{ user: User }>("/api/auth/me")
      .then(({ user }) => setState({ user, loading: false }))
      .catch(() => setState({ user: null, loading: false }));
  }, []);

  return <AuthContext.Provider value={state}>{children}</AuthContext.Provider>;
}

export const useAuth = () => useContext(AuthContext);
```

```tsx
// Usage in any component:
const { user, loading } = useAuth();
if (loading) return <Spinner />;
if (!user) return <Navigate to="/login" />;
```

---

### `POST /api/auth/logout`

Clears the session cookie. The user is signed out immediately.

**Auth required:** No

**Response:**

```json
{ "ok": true }
```

**Frontend usage:**

```ts
async function logout() {
  await api.post("/api/auth/logout");
  window.location.href = "/"; // hard redirect to clear any cached state
}
```

---

## 6. Connection APIs

Google services must be individually connected before automations can use them.
Each service uses incremental OAuth — connecting Calendar doesn't give access
to Gmail. These endpoints manage which services are connected.

### `GET /api/connections`

Lists all available services and their current connection status. Use this to
render your dashboard connection cards.

**Auth required:** Yes

**Response:**

```json
{
  "connections": [
    {
      "service": "calendar",
      "label": "Google Calendar",
      "description": "List events and free/busy. Create/update/cancel require explicit approval.",
      "requires_oauth": true,
      "connected": true,
      "status": "active",
      "granted_scopes": ["https://www.googleapis.com/auth/calendar.events"],
      "last_synced_at": "2026-06-25T10:40:00"
    },
    {
      "service": "gmail",
      "label": "Gmail",
      "description": "Search and read emails. Send/draft require explicit approval.",
      "requires_oauth": true,
      "connected": false,
      "status": "disconnected",
      "granted_scopes": [],
      "last_synced_at": null
    },
    {
      "service": "maps",
      "label": "Google Maps",
      "description": "Search places, get directions and distance matrix.",
      "requires_oauth": false,
      "connected": true,
      "status": "available",
      "granted_scopes": [],
      "last_synced_at": null
    }
  ]
}
```

**Service keys:**

| `service` | Label | OAuth? |
|---|---|---|
| `gmail` | Gmail | Yes |
| `contacts` | Google Contacts | Yes |
| `calendar` | Google Calendar | Yes |
| `tasks` | Google Tasks | Yes |
| `meet` | Google Meet | Yes (via Calendar) |
| `maps` | Google Maps | No (server API key) |
| `weather` | Weather | No (server API key) |

**Frontend usage — dashboard cards:**

```tsx
const { connections } = await api.get<{ connections: Connection[] }>("/api/connections");

return connections.map(conn => (
  <div key={conn.service} className="card">
    <h3>{conn.label}</h3>
    <p>{conn.description}</p>
    <span className={conn.connected ? "badge green" : "badge gray"}>
      {conn.connected ? "Connected" : "Not connected"}
    </span>
    {conn.requires_oauth && !conn.connected && (
      <button onClick={() => connectService(conn.service)}>Connect</button>
    )}
    {conn.connected && (
      <button onClick={() => disconnectService(conn.service)}>Disconnect</button>
    )}
  </div>
));
```

---

### `GET /api/connections/{service}/capabilities`

Lists what actions a specific service connector supports, with its parameters.

**Auth required:** Yes

**Path params:** `service` — one of `gmail`, `calendar`, `tasks`, `contacts`, `meet`, `maps`, `weather`

**Response:**

```json
{
  "service": "calendar",
  "capabilities": [
    {
      "name": "create_event",
      "mode": "write",
      "description": "Create a calendar event (optionally with a Meet link). Requires approval.",
      "params": {
        "title": "string",
        "start": "ISO8601",
        "end": "ISO8601",
        "timezone": "IANA"
      }
    },
    {
      "name": "list_events",
      "mode": "read",
      "description": "List upcoming calendar events.",
      "params": {
        "max_results": "integer",
        "time_min": "ISO8601"
      }
    }
  ]
}
```

---

### `POST /api/connections/{service}/connect`

Starts the OAuth flow for one service. For OAuth services, redirect the browser
to the returned `authorization_url`. For non-OAuth services (maps, weather),
returns the current availability status immediately.

**Auth required:** Yes

**Request body:** None

**Response (OAuth service):**

```json
{
  "requires_oauth": true,
  "authorization_url": "https://accounts.google.com/o/oauth2/v2/auth?..."
}
```

**Response (API-key service like maps):**

```json
{
  "requires_oauth": false,
  "status": {
    "service": "maps",
    "connected": true,
    "status": "available"
  }
}
```

**Frontend usage:**

```ts
async function connectService(service: string) {
  const data = await api.post<{ requires_oauth: boolean; authorization_url?: string }>(
    `/api/connections/${service}/connect`
  );

  if (data.requires_oauth && data.authorization_url) {
    window.location.href = data.authorization_url; // browser redirect to Google
  } else {
    // Non-OAuth service — refresh the connections list
    refreshConnections();
  }
}
```

---

### `POST /api/connections/{service}/disconnect`

Disconnects one service by removing its OAuth scopes. If it was the last
connected service, the entire Google grant is revoked.

**Auth required:** Yes

**Response:**

```json
{
  "service": "calendar",
  "disconnected": true
}
```

**Frontend usage:**

```ts
async function disconnectService(service: string) {
  await api.post(`/api/connections/${service}/disconnect`);
  refreshConnections(); // re-fetch and update the UI
}
```

---

### `POST /api/connections/account/revoke`

Fully disconnects the Google account and deletes all stored tokens. Use this
for a "Sign out of Google" / "Remove all data" button.

**Auth required:** Yes

**Response:**

```json
{
  "ok": true,
  "message": "Google account disconnected and tokens removed."
}
```

---

## 7. Automation APIs — Chat Flow

This is the **recommended flow** for the main automation chat page. The user
types a natural-language request, the backend collects any missing details over
multiple turns, then the frontend shows a preview and the user approves.

### How the chat flow works (step by step)

```
User types: "Create a calendar event called client meeting tomorrow at 4pm"
    │
    ▼
POST /api/automation/collect  { message, state: null }
    │
    ├── complete: false  →  Show questions to the user
    │       "What should be the end time or duration?"
    │           │
    │           ▼
    │   POST /api/automation/collect  { message: "1 hour", state: <prev state> }
    │
    └── complete: true
            │
            ├── WRITE + service connected  →  executed inline THIS turn
            │       executed: true, reply: "executed"
            │       summary: "Updated successfully. Changes made: …"  (render this)
            │       success: { title, date, start, end, guests, meet_link }
            │
            └── otherwise (not connected / provider ambiguous)  →  preview panel
                    payload: { title, start, end, timezone }
                    mode: "write"  →  Show "Approve and Run" button
                        │
                        ▼
                POST /api/automation/approve  { tool, params: payload }
                        │
                        ▼
                    result: { status: "created", event_id: "...", html_link: "..." }
```

> **Inline execution:** when the required service is already connected, a
> fully-collected write is executed inside `/collect` and returned as
> `executed: true` with a `summary` — the client renders the summary rather than
> holding a separate approve step. The `/approve` + preview path below still
> exists for the not-connected / provider-ambiguous cases. See
> [Reply kinds & conversational behaviours](#reply-kinds--conversational-calendarcontact-behaviours)
> for the follow-up-update, change-summary, read-only, and contact-resolution
> rules added to this flow.

---

### `POST /api/automation/collect`

The main chat endpoint. Drives the requirement-collection flow.
Call it on every user message. Pass the `state` returned by the previous
response back in — this is how the backend remembers what it already knows.

**Auth required:** Yes

**Request:**

```json
{
  "message": "Create a calendar event called client meeting tomorrow at 4pm",
  "state": null,
  "conversation_id": "665f0000aaaa1111bbbb2222"
}
```

> For follow-up turns, pass the `state` object returned by the previous response.
>
> `conversation_id` (optional) makes the reply **context-aware**: the backend
> loads that conversation's own recent history first. When present, matched
> responses also include `suggestions` (array of short follow-up strings) and
> `referenced_attachment` (the attachment resolved from a phrase like "the PDF I
> uploaded earlier", or `null`). See [§12 Chat APIs](#12-chat-apis) for how to
> create a conversation and persist messages.

**Response — more information needed (`complete: false`):**

```json
{
  "matched": true,
  "intent": "create_calendar_event",
  "action": "create_calendar_event",
  "tool": "calendar_create_event",
  "function": "calendar_create_event",
  "mode": "write",
  "collected": {
    "title": "Client meeting",
    "startDate": "2026-06-30",
    "startTime": "16:00"
  },
  "connected": true,
  "complete": false,
  "missing_fields": ["end"],
  "questions": [
    {
      "field": "end",
      "fields": ["endTime", "duration"],
      "question": "What should be the end time or duration?",
      "input_type": "text",
      "placeholder": "5 pm, or 1 hour",
      "suggestions": ["30 minutes", "1 hour", "2 hours"]
    }
  ],
  "state": {
    "intent": "create_calendar_event",
    "collected": {
      "title": "Client meeting",
      "startDate": "2026-06-30",
      "startTime": "16:00"
    },
    "asked": ["endTime", "duration"]
  }
}
```

**Response — all information collected (`complete: true`):**

```json
{
  "matched": true,
  "intent": "create_calendar_event",
  "action": "create_calendar_event",
  "tool": "calendar_create_event",
  "function": "calendar_create_event",
  "mode": "write",
  "collected": {
    "title": "Client meeting",
    "startDate": "2026-06-30",
    "startTime": "16:00",
    "duration": 60
  },
  "connected": true,
  "complete": true,
  "missing_fields": [],
  "questions": [],
  "payload": {
    "title": "Client meeting",
    "start": "2026-06-30T16:00:00",
    "end": "2026-06-30T17:00:00",
    "timezone": "Asia/Kolkata"
  },
  "state": {
    "intent": "create_calendar_event",
    "collected": {},
    "asked": []
  }
}
```

**Response — no match:**

```json
{
  "matched": false,
  "message": "I couldn't match that to an automation yet. Try naming what you'd like to do..."
}
```

**TypeScript types:**

```ts
interface Question {
  field: string;
  fields?: string[];
  question: string;
  input_type: "text" | "textarea" | "email_list" | "email" | "datetime";
  placeholder?: string;
  suggestions?: string[];
}

interface CollectResponse {
  matched: boolean;
  reply?: string;         // reply KIND for a prose (matched:false) turn — see "Reply kinds" below
  message?: string;       // user-facing text (matched:false replies, and executed action summaries)
  intent?: string;        // e.g. "create_calendar_event"
  action?: string;        // same as intent
  tool?: string;          // e.g. "calendar_create_event"
  function?: string;      // same as tool
  mode?: "read" | "write";
  collected?: Record<string, unknown>;  // fields collected so far
  connected?: boolean;    // is the required Google service connected?
  complete?: boolean;     // true = ready to approve/execute
  executed?: boolean;     // true when a connected WRITE ran inline this turn (no /approve needed)
  summary?: string;       // natural-language "what I did"; updates/deletes carry a full change summary
  success?: Record<string, unknown>; // structured success card (title/date/start/end/guests/meet_link/…)
  result?: Record<string, unknown>;   // raw connector result, or a read result ({events|messages|contacts})
  missing_fields?: string[];
  questions?: Question[];
  payload?: Record<string, unknown>;   // final params to pass to approve/execute
  suggestions?: string[];              // follow-up chips (present when conversation_id is passed)
  referenced_attachment?: unknown;     // attachment resolved from a phrase like "the PDF I uploaded", else null
  state?: unknown;        // opaque — pass back unchanged on next turn (carries calendar_context event memory)
}
```

### Reply kinds & conversational calendar/contact behaviours

For a **prose** turn (`matched: false`) the `reply` field names the kind so the
client can render it (all carry a ready-to-show `message`; unknown kinds should
fall back to printing `message`). A **write executed inline** returns
`matched: true, executed: true` with a `summary` (and a `success` card) instead.

| `reply` | When | Extra fields |
|---|---|---|
| `executed` | a connected write ran this turn (create/update/delete) | `executed:true`, `summary`, `success`, `result`, `state` |
| `attendee_confirm` | a name resolved to candidate(s) needing confirmation/pick | `message` (numbered list), `state` |
| `attendee_email` | a name matched no contact — asks for the address | `message`, `state` |
| `attendee_not_on_event` | "remove X" where X isn't on the event | `message` |
| `event_changes` | "what did you change / what are the updated timings?" | `message` (the before→after diff) |
| `event_details` | "show me the event details / see the timings" | `message` (Title/Date/Start/End/Guests/Location/Meet) |
| `calendar_read` | "who am I meeting today? / do I have meetings today?" | `message` (the day's events + who + when) |
| `contacts_list` | "show/list my contacts" | `message`, `result.contacts`, `result.display:"contact_list"` |
| `contacts_search` | "what's Rizwan's number / email?" (people lookup) | `message`, `result.contacts` (when present) |
| `contacts_write` | contact create/update/delete prose outcome | `message`, `state` |
| `contact_selection` | "which Rizwan?" — pick among contact candidates | `message` (numbered list), `state` |
| `place_confirm` | destination-aware travel found one high-confidence Places match | `message` ("Did you mean …?"), `places`, `suggestions`, `state` (`pending_destination`) |
| `place_selection` | destination was ambiguous — never auto-picked | `message` (numbered list), `places`, `suggestions`, `state` |
| `event_location_confirm` | ask to save the confirmed place onto an upcoming location-less event | `message`, `suggestions`, `state` |
| `travel_plan` | destination confirmed; trip planned via Epic E3 `plan_travel` | `message`, `result` (destination/distance/duration/traffic/leave_by/arrive_by/weather/summary/suggestions), `suggestions` |
| `place_not_found` | Places returned no matches for the destination phrase | `message` |
| `task_reminder` | bare "set reminder for 5pm" bound to the recent **task** | `message`, `executed`/`summary` when the due update ran |
| `clarify_reminder_target` | reminder ask while both a recent task **and** event are active | `message` (asks task vs calendar) |
| `clarify_domain` | ambiguous bare inventory ("what do I have?") | `message` |
| `email_result` | a vague mail query ("anything new?") | `message`, `result.messages`, `result.display:"mail_list"` |
| `clarify_provider` | both Google + Microsoft connected, a write needs one chosen | `message`, `state` |
| `workflow_cancelled` / `conflict_cancelled` / `delete_scope_cancelled` | user cancelled mid-flow ("cancel", "never mind") | `message` — pending state is cleared; the reply is **not** re-routed as a delete tool |

### Domain routing, tasks, contacts & pending intent (this branch)

`/collect` classifies the message's **domain before** tool routing so domains
do not steal each other's turns. Priority (explicit cues win):

**Destination-aware travel:** phrases like "I'm going to …", "headed to …",
"take me to …" resolve via Places search first (`place_confirm` /
`place_selection`). After confirmation the assistant may ask to attach the
place to an upcoming calendar event that has no location
(`event_location_confirm` / `event_selection`), then runs Epic E3
`plan_travel`. Daily Brief does **not** infer destinations — it only reads the
saved event `location`.

#### Destination-aware travel (chat → brief)

Orchestration lives in `backend/app/automation/destination_travel.py` and is
wired from `/api/automation/collect`. It reuses Epic E3
`travel_planner.plan_travel` (no duplicated Maps/weather logic).

**Trigger phrases** (→ tool `travel_plan_trip`):

| Examples | Notes |
|---|---|
| `I'm going to Kempegowda Airport` | Beats casual calendar "I'm going to …" create |
| `headed to Infosys` / `travelling to Phoenix Mall` | Fuzzy Places search |
| `take me to Gateway of India` / `leave for the office` | Same confirm path |

**Multi-turn flow**

1. Extract destination → Places text search (optional `locationBias` from the user's live coords).
2. **High confidence** (single match, or one exact name match) → `place_confirm` ("Did you mean …?"). **Never** silently picks among multiple results → `place_selection` (numbered list).
3. User confirms / picks a place.
4. Upcoming events in the next ~36h **without** a `location`:
   - one → `event_location_confirm`
   - many → `event_selection` (`action: set_location`)
   - none, or user declines → skip calendar write
5. On event yes: `calendar_update_event` (or Outlook twin) with `confirmed=true` (no second Approve card).
6. Run `plan_travel` → `reply: travel_plan` with `result` + `suggestions`.

**`travel_plan` `result` shape** (same fields the Daily Brief `travel` card uses):

```json
{
  "destination": "Kempegowda International Airport Bengaluru, KIAL Rd…",
  "origin": "your current location",
  "distance_km": 35.0,
  "duration_text": "55 min",
  "duration_seconds": 3300,
  "traffic_aware": true,
  "heavy_traffic": true,
  "leave_by": "2026-07-22T18:05:00+05:30",
  "arrive_by": "2026-07-22T20:00:00+05:30",
  "weather": { "condition": "Light rain", "summary": "…" },
  "summary": "Here's your trip to … I'd recommend leaving by 6:05 PM…",
  "suggestions": [
    "Leave by 6:05 PM to arrive comfortably.",
    "Traffic is heavier than usual on this route right now.",
    "Rain is likely along the way — leaving a little earlier is a good idea.",
    "It's an airport — allow extra time for check-in and security."
  ]
}
```

Pass `state` back on every confirm turn (`pending_destination` under
`state.calendar_context`). Cancel phrases (`cancel`, `never mind`) clear it.

**How to test (manual)**

1. Sign in at the app, open **Automation** chat; connect Google Calendar; allow location.
2. `I'm going to Kempegowda Airport.` → expect `place_confirm` → **Yes**.
3. If an upcoming event has no location → expect attach prompt → **Yes** (writes location) or **No — just plan travel**.
4. Expect `travel_plan` message + suggestion chips.
5. Refresh `GET /api/brief` — `travel` should be non-null when the next upcoming event now has a location; `suggestions` includes weather + travel tips.

**Automated:** `pytest tests/test_destination_travel.py tests/test_travel_planner.py`.

1. **Tasks** — `"add a new task"`, `"create task"`, `"make a task"` → always
   Tasks (`tasks_create_task` / Microsoft To Do twin). Never Contacts.
2. **Contacts** — contact / address-book / `"<name>'s number|email"`.
3. **Email** — send/compose, inbox, unread, bare `"mails"`.
4. **Calendar / other** — existing calendar, overview, knowledge, keyword, LLM paths.

**Task reminders (not a new calendar event by default).** After a task is created,
`state.calendar_context` (and server-side conversation memory when
`conversation_id` is set) remembers `last_created_task` / `last_selected_task`.
Bare reminder phrasing then binds to that task:

| User says (after creating a task) | Behaviour |
|---|---|
| `"set reminder for 5pm"`, `"remind me at 5"`, `"set remainder for 5pm"` | Updates the **task due** (`task_reminder`); does **not** create a calendar event |
| `"remind me to call mom at 5"` (new subject) | Still a calendar `create_reminder` |
| Reminder while **both** a recent task and a referenced event are active | `clarify_reminder_target` — ask which one |

**Contact create.** Name is the only hard requirement. Phone and email are
optional (Google Contacts allows name-only / phone-only). Suggestions such as
"Add without email" are only offered when the backend can execute them.

**Pending intent / confirm replies.** While a workflow is mid-collection or a
confirm is pending, generic affirmations resolve against that pending action —
they are **not** reclassified as a new domain:

- `"yes"`, `"okay"`, `"sure"`, `"do it"`, `"add it"`, `"continue"`, `"go ahead"`
- A mid-flow `"cancel"` / `"never mind"` tears the pending workflow down
  centrally (`workflow_cancelled` / related) instead of being read as
  `"cancel <an event>"`.

**`state.calendar_context` memory keys** the client should round-trip when
present (also persisted server-side per `conversation_id`):
`last_selected_event`, `last_updated_event`, `last_created_event`,
`last_viewed_event`, `last_search_results`, `last_person`, `last_change`,
`last_created_task`, `last_selected_task`,
`pending_destination` (destination-aware travel confirm / place pick / event attach).

**Executed write — inline (calendar create/update/delete).** When the target
service is connected, a fully-collected write runs inside `/collect` (no separate
`/approve` round-trip) and returns:

```json
{
  "matched": true,
  "executed": true,
  "reply": "executed",
  "tool": "calendar_update_event",
  "summary": "Updated successfully.\n\nChanges made:\n• Time: 6:45 PM–7:00 PM → 8:00 PM–9:00 PM\n• Added attendee: Rizwan <rizwan@example.com>\n\nCurrent event:\nTitle: Project Sync\nDate: 23 July\nStart: 8:00 PM\nEnd: 9:00 PM\nGuests:\n• Rizwan <rizwan@example.com>",
  "success": { "kind": "calendar_event_updated", "title": "Project Sync", "date": "23 July", "start": "8:00 PM", "end": "9:00 PM", "guests": ["rizwan@example.com"], "meet_link": null },
  "result": { "status": "updated", "event_id": "abc123", "attendees": ["rizwan@example.com"] },
  "state": { "calendar_context": { "last_updated_event": {}, "last_change": {} } }
}
```

- **Update replies now carry a before→after change summary** (only fields that
  actually changed) plus the current event, sourced from the connector result and
  formatted from the event's real timezone-aware datetime (so 6:45 PM never shows
  as 6:45 AM). A **delete** returns `"Event deleted successfully."` + the deleted
  event's details. Render `summary` as the assistant's message.

**Follow-up modifications keep the same event (never a new create).** After an
event is created/updated, its context is remembered in `state.calendar_context`
(and persisted server-side per `conversation_id`, so it survives even if the
client drops `state`). Bare follow-ups then resolve to an **update** of that
event, not a new one:

- `"add Jagan"` / `"invite Shruthi"` / `"add rizwan in that"` → adds an attendee
  (only the extracted **name** is searched — filler like "in that", "to the
  meeting" is stripped).
- `"remove Nidhi"` / `"remove nidhi from the meeting"` → removes that attendee.
- `"move it to 5pm"` / `"change it to tomorrow"` → reschedules it.
- `"cancel the meeting"` → cancels it.

Send these as ordinary `/collect` messages (with `conversation_id`); no special
flags. A genuinely new request ("schedule **a** meeting …") still creates.

**Read-only event questions never modify.** `"what did you change?"`,
`"what are the updated timings?"`, `"show me the event details"`, `"can you show
me what you updated"` are answered from the remembered event / change snapshot
(`event_changes` / `event_details`) and **never** invoke `calendar_update_event`.

**Attendee/contact resolution.** A name is resolved across sources in confidence
order — Google Contacts (exact before partial) → Microsoft Contacts → synced
directory (saved contacts, then previous calendar attendees, then email
correspondents) — with automated/no-reply/mailer-daemon/notification addresses
filtered out and spelling variants matched fuzzily (Shruthi/Sruthi/Shruti). A
single exact match on a follow-up is added automatically; several matches return
`attendee_confirm`; none returns `attendee_email`. **No email is ever fabricated**
— if nothing verified is found, the assistant asks for the address. `"show my
contacts"` (`contacts_list`) returns a merged, de-duplicated list across all those
sources, not Google alone.

**Complete React component example:**

```tsx
// AutomationChat.tsx
import { useState } from "react";
import { api } from "../api/client";

export function AutomationChat() {
  const [input, setInput] = useState("");
  const [flow, setFlow] = useState<CollectResponse | null>(null);
  const [reply, setReply] = useState("");
  const [result, setResult] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // First message — starts a new request
  async function startRequest() {
    if (!input.trim() || busy) return;
    setBusy(true);
    setError(null);
    setFlow(null);
    setResult(null);
    try {
      const data = await api.post<CollectResponse>("/api/automation/collect", {
        message: input.trim(),
        state: null,
      });
      setFlow(data);
      setInput("");
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  // Follow-up turn — answer a question
  async function sendReply() {
    if (!reply.trim() || busy || !flow) return;
    setBusy(true);
    setError(null);
    try {
      const data = await api.post<CollectResponse>("/api/automation/collect", {
        message: reply.trim(),
        state: flow.state,   // ← always pass the previous state back
      });
      setReply("");
      setFlow(data);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  // Final step — user approves the action
  async function approveAndRun() {
    if (!flow?.complete || busy) return;
    setBusy(true);
    setError(null);
    try {
      const path = flow.mode === "write"
        ? "/api/automation/approve"
        : "/api/automation/execute";
      const data = await api.post<{ result?: unknown }>(path, {
        tool: flow.tool,
        params: flow.payload,
      });
      setResult(data.result);
      setFlow(null);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      {/* Main input */}
      <input value={input} onChange={e => setInput(e.target.value)} placeholder="What would you like to do?" />
      <button onClick={startRequest} disabled={busy}>Start</button>

      {/* Questions (collecting phase) */}
      {flow && !flow.complete && flow.matched && (
        <div>
          {flow.questions?.map(q => <p key={q.field}>{q.question}</p>)}
          {/* Optional suggestion chips */}
          {flow.questions?.[0]?.suggestions?.map(s => (
            <button key={s} onClick={() => { setReply(s); }}>
              {s}
            </button>
          ))}
          <input value={reply} onChange={e => setReply(e.target.value)} placeholder="Your answer..." />
          <button onClick={sendReply} disabled={busy}>Answer</button>
        </div>
      )}

      {/* Preview + approve (complete phase) */}
      {flow?.complete && (
        <div>
          <h3>Review & Approve</h3>
          <p>Action: {flow.intent}</p>
          <pre>{JSON.stringify(flow.payload, null, 2)}</pre>
          {flow.connected === false && <p>⚠ Connect {flow.tool?.split("_")[0]} first.</p>}
          <button onClick={approveAndRun} disabled={busy}>Approve and Run</button>
        </div>
      )}

      {/* Result */}
      {result && <pre>{JSON.stringify(result, null, 2)}</pre>}
      {error && <p style={{ color: "red" }}>{error}</p>}

      {/* No match */}
      {flow && !flow.matched && <p>{flow.message}</p>}
    </div>
  );
}
```

---

### `POST /api/automation/collect/async`

Non-blocking variant of `/collect`. Instead of holding the HTTP request open
for the (~20s, LLM-bound) turn, it enqueues the work as an **async job** and
returns immediately with `202 Accepted`. Poll `GET /api/jobs/{job_id}` or
subscribe to `GET /api/jobs/{job_id}/stream` (see [§18](#18-async-jobs-api)); the
finished job's `result` has the **identical shape** `/collect` returns.

> If the queue is disabled or Redis is unavailable the job runs inline and comes
> back already `completed` — the client code path is the same either way.

**Auth required:** Yes · **Rate limited**

**Request:** same body as `/collect`
(`message`, `state`, `conversation_id`, `user_location`, `attachment_ids`, `timezone`).

**Response** `202 Accepted`**:**

```json
{
  "job_id": "665f…",
  "kind": "collect",
  "conversation_id": "665a…",
  "status": "queued",
  "progress": 0,
  "result": null,
  "error": null,
  "retry_count": 0,
  "created_at": "2026-07-16T10:00:00+00:00",
  "started_at": null,
  "finished_at": null
}
```

---

### `POST /api/automation/chat/stream`

Streaming counterpart to `/collect`. Same request body, but the assistant's
free-form prose reply (a vision answer or smalltalk) streams incrementally as
**Server-Sent Events**. Both the user's and the assistant's messages are
persisted server-side once the turn resolves.

Structured/tool-routing results (slot-filling questions, a completed payload
awaiting approval) are **not** streamed token-by-token — they arrive as a single
`done` event carrying the same JSON shape `/collect` returns, because the
chip/approve UI needs it atomically.

**Auth required:** Yes · **Rate limited**

**Request:** same body as `/collect`.

**Response:** `text/event-stream`. Event sequence:

| `event:` | `data:` payload |
|---|---|
| `meta` | Turn metadata (conversation id, kind) |
| `chunk` | `{ "text": "…" }` — one incremental prose fragment (repeats) |
| `done` | The final `/collect`-shaped result envelope |
| `saved` | `{ "message_id": "…" }` once persisted |
| `error` | `{ "error": "…", "message": "…" }` on failure |

```ts
const res = await fetch(`${BASE}/api/automation/chat/stream`, {
  method: "POST",
  headers: { "Content-Type": "application/json", ...authHeader },
  credentials: "include",
  body: JSON.stringify({ message, conversation_id }),
});
const reader = res.body!.getReader();
// parse `event:`/`data:` lines; append `chunk.text` to the bubble,
// then replace with `done` when it arrives.
```

> Transport note: when the Celery queue is enabled the turn runs on a worker and
> its events are relayed over Redis pub/sub; otherwise it streams in-process. The
> event contract above is byte-identical in both modes.

---

### `GET /api/automation/tools`

Returns the complete tool catalog — every action the system can perform. Use
this to display available actions or build a custom automation builder.

**Auth required:** Yes

**Response:**

```json
{
  "tools": [
    {
      "name": "calendar_create_event",
      "connector": "calendar",
      "action": "create_event",
      "mode": "write",
      "requires_confirmation": true,
      "description": "Create a calendar event (optionally with a Meet link). Requires approval.",
      "input_schema": {
        "type": "object",
        "properties": {
          "title": { "type": "string" },
          "start": { "type": "string", "format": "date-time" },
          "end": { "type": "string", "format": "date-time" },
          "timezone": { "type": "string" }
        }
      }
    }
  ]
}
```

---

### `POST /api/automation/interpret`

Takes a natural-language instruction and returns matching tool suggestions with
clarification info. Useful for an advanced automation builder UI where you want
to show the user which tool will be used without starting the collect flow.

**Auth required:** Yes

**Request:**

```json
{
  "instruction": "Create a calendar event tomorrow at 4 pm"
}
```

**Response:**

```json
{
  "matched": true,
  "suggestions": [
    {
      "tool": "calendar_create_event",
      "params": {},
      "matched_keywords": [],
      "source": "ai",
      "reason": "User wants to create a calendar event.",
      "mode": "write",
      "requires_confirmation": true,
      "connected": true,
      "clarification": {
        "complete": false,
        "missing_fields": ["title", "end"]
      }
    }
  ]
}
```

---

## 8. Automation APIs — Direct Execute/Approve

Use these when you already know the exact tool and params (e.g., from the
collect flow or a workflow builder), and do not need the multi-turn chat.

### `POST /api/automation/execute`

- For **read** tools: runs immediately and returns the result.
- For **write** tools: returns a preview only. **Nothing is written.** The user
  must then call `/approve` to confirm.

**Auth required:** Yes

**Request (read tool):**

```json
{
  "tool": "maps_search_places",
  "params": {
    "query": "cafes near Bengaluru",
    "max_results": 5
  }
}
```

**Response (read tool — immediate result):**

```json
{
  "mode": "read",
  "tool": "maps_search_places",
  "result": {
    "query": "cafes near Bengaluru",
    "places": [
      {
        "place_id": "places/abc123",
        "name": "Third Wave Coffee",
        "address": "Indiranagar, Bengaluru",
        "location": { "latitude": 12.978, "longitude": 77.638 },
        "rating": 4.5
      }
    ],
    "count": 1
  }
}
```

**Request (write tool — preview only):**

```json
{
  "tool": "calendar_create_event",
  "params": {
    "title": "Client meeting",
    "start": "2026-06-30T16:00:00",
    "end": "2026-06-30T17:00:00",
    "timezone": "Asia/Kolkata"
  }
}
```

**Response (write tool — preview returned, NOT executed):**

```json
{
  "mode": "write",
  "tool": "calendar_create_event",
  "requires_confirmation": true,
  "connector": "calendar",
  "action": "create_event",
  "executed": false,
  "preview": {
    "summary": "Client meeting",
    "start": { "dateTime": "2026-06-30T16:00:00", "timeZone": "Asia/Kolkata" },
    "end":   { "dateTime": "2026-06-30T17:00:00", "timeZone": "Asia/Kolkata" },
    "calendar_id": "primary"
  },
  "params": {
    "title": "Client meeting",
    "start": "2026-06-30T16:00:00",
    "end": "2026-06-30T17:00:00",
    "timezone": "Asia/Kolkata"
  }
}
```

---

### `POST /api/automation/approve`

Executes a write action after the user has seen the preview and clicked
"Approve". This is the step that actually creates the event / sends the email /
creates the task.

**Auth required:** Yes

**Request:**

```json
{
  "tool": "calendar_create_event",
  "params": {
    "title": "Client meeting",
    "start": "2026-06-30T16:00:00",
    "end": "2026-06-30T17:00:00",
    "timezone": "Asia/Kolkata"
  }
}
```

**Response:**

```json
{
  "mode": "write",
  "tool": "calendar_create_event",
  "executed": true,
  "requires_confirmation": true,
  "result": {
    "status": "created",
    "event_id": "abc123xyz",
    "html_link": "https://calendar.google.com/calendar/event?eid=...",
    "hangout_link": null
  }
}
```

---

## 9. Workflow APIs

Workflows are saved automations. Each workflow has a name, an optional
natural-language goal, and an `action_config` that specifies which tool to run
and with what parameters. Users can run them on demand.

### `GET /api/automation/workflows`

Lists all saved workflows for the signed-in user.

**Auth required:** Yes

**Response:**

```json
{
  "workflows": [
    {
      "id": "665f1234abcd",
      "name": "Morning digest",
      "natural_language_goal": "summarize unread emails",
      "enabled": false,
      "trigger_type": "manual",
      "trigger_config": {},
      "action_config": {
        "tool": "gmail_list_unread",
        "params": {}
      },
      "created_at": "2026-06-25T10:00:00",
      "updated_at": "2026-06-25T10:00:00"
    }
  ]
}
```

---

### `POST /api/automation/workflows`

Creates a new workflow.

**Auth required:** Yes

**Request:**

```json
{
  "name": "Morning digest",
  "natural_language_goal": "summarize unread emails",
  "trigger_type": "manual",
  "trigger_config": {},
  "action_config": {
    "tool": "gmail_list_unread",
    "params": {}
  },
  "enabled": false
}
```

> `trigger_type` should be `"manual"` for now (scheduled triggers are not yet implemented).
> `auto_confirm: true` in `action_config` will skip the approval step for write tools.

**Response: `201 Created`**

```json
{
  "workflow": {
    "id": "665f1234abcd",
    "name": "Morning digest",
    "natural_language_goal": "summarize unread emails",
    "enabled": false,
    "trigger_type": "manual",
    "trigger_config": {},
    "action_config": { "tool": "gmail_list_unread", "params": {} },
    "created_at": "2026-06-25T10:00:00",
    "updated_at": "2026-06-25T10:00:00"
  }
}
```

---

### `GET /api/automation/workflows/{workflow_id}`

Gets a single workflow by ID.

**Auth required:** Yes

**Response:**

```json
{
  "workflow": {
    "id": "665f1234abcd",
    "name": "Morning digest",
    "natural_language_goal": "summarize unread emails",
    "enabled": false,
    "trigger_type": "manual",
    "trigger_config": {},
    "action_config": {}
  }
}
```

---

### `PATCH /api/automation/workflows/{workflow_id}`

Updates one or more fields of a workflow. Only send the fields you want to change.

**Auth required:** Yes

**Request (example: enable a workflow and set auto-confirm):**

```json
{
  "enabled": true,
  "action_config": {
    "tool": "calendar_create_event",
    "params": {
      "title": "Daily standup",
      "start": "2026-06-30T09:00:00",
      "end": "2026-06-30T09:30:00",
      "timezone": "Asia/Kolkata"
    },
    "auto_confirm": false
  }
}
```

**Response:**

```json
{
  "workflow": {
    "id": "665f1234abcd",
    "name": "Morning digest",
    "enabled": true,
    "action_config": { "tool": "calendar_create_event", "params": {} }
  }
}
```

---

### `DELETE /api/automation/workflows/{workflow_id}`

Deletes a workflow permanently.

**Auth required:** Yes

**Response:**

```json
{ "ok": true }
```

---

### `GET /api/automation/workflows/{workflow_id}/runs`

Gets the run history for a workflow.

**Auth required:** Yes

**Response:**

```json
{
  "runs": [
    {
      "id": "665fabc123",
      "workflow_id": "665f1234abcd",
      "status": "succeeded",
      "input_summary": "summarize unread emails",
      "output_summary": "Completed.",
      "started_at": "2026-06-25T10:00:00",
      "completed_at": "2026-06-25T10:01:00",
      "error_message": null
    }
  ]
}
```

**Run statuses:**

| Status | Meaning |
|---|---|
| `succeeded` | Action ran successfully |
| `failed` | Action failed (check `error_message`) |
| `awaiting_approval` | Write tool needs explicit user approval |

---

### `POST /api/automation/workflows/{workflow_id}/run`

Triggers a workflow's configured action.

- Read tools run immediately.
- Write tools pause and return a preview unless `auto_confirm: true` is set in `action_config`.

**Auth required:** Yes

**Response (write tool, awaiting approval):**

```json
{
  "run": {
    "id": "665fabc123",
    "status": "awaiting_approval",
    "output_summary": "Awaiting user approval for a write action.",
    "started_at": "2026-06-25T10:00:00",
    "completed_at": "2026-06-25T10:00:00",
    "error_message": null
  },
  "outcome": {
    "mode": "write",
    "tool": "calendar_create_event",
    "requires_confirmation": true,
    "executed": false,
    "preview": { "summary": "Daily standup", "start": {}, "end": {} }
  }
}
```

**Response (read tool, completed):**

```json
{
  "run": {
    "id": "665fabc123",
    "status": "succeeded",
    "output_summary": "Completed."
  },
  "outcome": {
    "mode": "read",
    "tool": "gmail_list_unread",
    "result": { "messages": [] }
  }
}
```

**Frontend usage — run a workflow and handle approval:**

```ts
async function runWorkflow(workflowId: string) {
  const { run, outcome } = await api.post<{
    run: { id: string; status: string };
    outcome: { mode: string; executed: boolean; preview?: unknown; result?: unknown };
  }>(`/api/automation/workflows/${workflowId}/run`);

  if (outcome.mode === "write" && !outcome.executed) {
    // Show the preview and an "Approve" button
    showPreview(outcome.preview);
  } else {
    // Read tool ran immediately
    showResult(outcome.result);
  }
}
```

---

## 10. Maps APIs

Convenience REST endpoints around the Maps connector. They use the
server-side `GOOGLE_MAPS_API_KEY` — the key never reaches the browser.

### `POST /api/maps/search`

Searches places by text query.

**Auth required:** Yes

**Request:**

```json
{
  "query": "cafes near Bengaluru",
  "max_results": 5
}
```

**Response:**

```json
{
  "query": "cafes near Bengaluru",
  "places": [
    {
      "place_id": "places/ChIJ...",
      "name": "Third Wave Coffee",
      "address": "Indiranagar, Bengaluru, Karnataka 560038, India",
      "location": { "latitude": 12.9716, "longitude": 77.6412 },
      "rating": 4.5
    }
  ],
  "count": 1
}
```

---

### `POST /api/maps/directions`

Returns route info between an origin and destination.

**Auth required:** Yes

**Request:**

```json
{
  "origin": "Mumbai Airport",
  "destination": "Gateway of India",
  "travel_mode": "DRIVE"
}
```

> `travel_mode` options: `"DRIVE"`, `"WALK"`, `"BICYCLE"`, `"TRANSIT"`

**Response:**

```json
{
  "origin": "Mumbai Airport",
  "destination": "Gateway of India",
  "travel_mode": "DRIVE",
  "distance_meters": 25000,
  "distance_km": 25.0,
  "duration": "3600s",
  "encoded_polyline": "sxmzDkz...",
  "static_map_path": "/api/maps/static-map?polyline=sxmzDkz..."
}
```

> Use `static_map_path` directly in an `<img>` tag to display the route map.

---

### `POST /api/maps/distance-matrix`

Returns distance and duration between multiple origins and destinations.

**Auth required:** Yes

**Request:**

```json
{
  "origins": ["Mumbai Airport", "Bandra Station"],
  "destinations": ["Gateway of India", "Bandra-Worli Sea Link"],
  "travel_mode": "DRIVE"
}
```

**Response:**

```json
{
  "origins": ["Mumbai Airport", "Bandra Station"],
  "destinations": ["Gateway of India", "Bandra-Worli Sea Link"],
  "cells": [
    {
      "origin_index": 0,
      "destination_index": 0,
      "origin": "Mumbai Airport",
      "destination": "Gateway of India",
      "distance_meters": 25000,
      "distance_km": 25.0,
      "duration": "3600s",
      "condition": "ROUTE_EXISTS"
    }
  ],
  "count": 4
}
```

---

### `GET /api/maps/static-map`

Proxies a Google Static Maps image. The API key is added server-side. Use the
URL directly in an `<img>` tag — the browser never sees the API key.

**Auth required:** Yes

**Query params:**

| Param | Required | Default | Description |
|---|---|---|---|
| `polyline` | No | — | Encoded route polyline (from directions) |
| `center` | No | — | Map center (e.g. `"Bengaluru"`) |
| `zoom` | No | — | Zoom level (1–20) |
| `size` | No | `640x400` | Image size in pixels |
| `scale` | No | `2` | Pixel density (1 or 2) |
| `markers` | No | — | Marker spec, e.g. `color:red|Bengaluru` (can repeat) |

**Response:** Image bytes (`image/png`)

**Frontend usage:**

```tsx
// Display a route map from directions response:
const { static_map_path } = await api.post("/api/maps/directions", { origin, destination });
return <img src={static_map_path} alt="Route map" />;

// Display a centered map with a marker:
return <img src="/api/maps/static-map?center=Bengaluru&zoom=12&markers=color:red|Bengaluru" alt="Map" />;
```

---

## 11. Audit Log API

### `GET /api/audit/logs`

Returns recent automation actions performed by the signed-in user.

**Auth required:** Yes

**Query params:**

| Param | Default | Max |
|---|---|---|
| `limit` | `50` | `200` |

**Response:**

```json
{
  "logs": [
    {
      "id": "665f1234abcd",
      "action_name": "calendar.create_event",
      "connector": "calendar",
      "request_summary": "{\"title\":\"Client meeting\"}",
      "result_summary": "{\"status\":\"created\",\"event_id\":\"abc123\"}",
      "confirmation_required": true,
      "confirmed_by_user": true,
      "created_at": "2026-06-25T10:00:00"
    }
  ]
}
```

**Frontend usage:**

```ts
const { logs } = await api.get<{ logs: AuditLog[] }>("/api/audit/logs?limit=20");
```

---

## 12. Chat APIs

### `POST /api/chat/attachments`

Uploads a file (e.g. a PDF or photo of school term dates) into the chat
assistant. The file is validated, stored, and recorded as **queued** for later
extraction. Extraction itself (reading the dates out of the file) is a separate
capability and does **not** happen on this request.

**Auth required:** Yes

**Content-Type:** `multipart/form-data`

**Request (form fields):**

| Field | Required | Description |
|---|---|---|
| `file` | Yes | The file to upload. Allowed types: `application/pdf`, `image/jpeg`, `image/png`. Max size: 10 MB. |
| `conversation_id` | No | Pre-link the upload to a conversation you own. The per-message link is set later when you save the message (see below). |

**Response:** `200 OK`

```json
{
  "attachment_id": "665f1234abcd5678ef900001",
  "conversation_id": "665f0000aaaa1111bbbb2222",
  "message_id": null,
  "filename": "term_dates.pdf",
  "content_type": "application/pdf",
  "size_bytes": 48213,
  "status": "queued",
  "created_at": "2026-07-07T18:30:00+00:00"
}
```

Reference the returned `attachment_id` when you save the message it belongs to
(pass it in `attachment_ids`). `status` starts at `queued` and later becomes
`processing` / `done` / `failed` once the extraction capability lands.

**Errors:**

| Status | `error` | When |
|---|---|---|
| 400 | `no_file` | No `file` field was sent |
| 400 | `unsupported_file_type` | File is not PDF/JPEG/PNG |
| 413 | `file_too_large` | File exceeds the 10 MB limit |
| 404 | `not_found` | `conversation_id` given but not owned by the caller |
| 401 | `unauthorized` | Missing/invalid session |

**Frontend usage:**

```ts
const form = new FormData();
form.append("file", fileInput.files[0]);
form.append("conversation_id", conversationId);   // optional
const res = await fetch("/api/chat/attachments", {
  method: "POST",
  body: form,          // do NOT set Content-Type; the browser sets the boundary
  credentials: "include",
});
const { attachment_id, status } = await res.json();
```

---

### `GET /api/chat/attachments/{attachment_id}`

Returns one attachment's metadata (owner only). Same shape as the upload
response.

**Auth required:** Yes

**Errors:** `404 not_found` (unknown or not owned by the caller), `401 unauthorized`.

---

### `GET /api/chat/attachments/{attachment_id}/file`

Streams the stored file back to its owner, served **inline** (so an image/PDF can
render in the browser). Use this as the `src`/`href` when displaying an
attachment under its message.

**Auth required:** Yes

**Response:** `200 OK` — the raw file bytes with the stored `Content-Type`.

**Errors:**

| Status | `error` | When |
|---|---|---|
| 404 | `not_found` | Unknown attachment or not owned by the caller |
| 404 | `file_missing` | Row exists but the stored file is gone from disk |
| 401 | `unauthorized` | Missing/invalid session |

---

### `DELETE /api/chat/attachments/{attachment_id}`

Permanently delete an attachment — its DB row **and** the stored file. Wire this
to the composer's "remove" (×) so a removed upload doesn't reappear when a
conversation's attachments are restored on reload.

**Auth required:** Yes

**Response** `200 OK`**:**

```json
{ "deleted": true, "attachment_id": "665c…" }
```

**Errors:** `404 not_found` (unknown or not owned).

---

### `POST /api/chat/conversations`

Creates a new conversation — a fresh, independent chat session with its own
context. Returns the conversation to store its `conversation_id` and send it on
subsequent message/upload/`collect` calls.

**Auth required:** Yes

**Request (JSON body):**

| Field | Required | Description |
|---|---|---|
| `title` | No | Optional title. If omitted, it is set automatically from the first user message. |

**Response:** `201 Created`

```json
{
  "conversation_id": "665f0000aaaa1111bbbb2222",
  "title": null,
  "created_at": "2026-07-08T06:20:00+00:00",
  "updated_at": "2026-07-08T06:20:00+00:00",
  "message_count": 0
}
```

---

### `GET /api/chat/conversations`

Lists the current user's conversations, most-recently-updated first — the data
for a ChatGPT-style sidebar.

**Auth required:** Yes

**Query params:**

| Param | Default | Max |
|---|---|---|
| `limit` | 50 | 100 |
| `offset` | 0 | — |

**Response:** `200 OK`

```json
{
  "conversations": [
    { "conversation_id": "665f...2222", "title": "What's the weather in London?",
      "created_at": "2026-07-08T06:20:00+00:00", "updated_at": "2026-07-08T06:25:00+00:00" }
  ],
  "count": 1
}
```

---

### `GET /api/chat/conversations/{conversation_id}`

Loads a complete conversation: every message in chronological order, with each
message's attachments **nested under that message**. This is what a client calls
when the user reopens a conversation from the sidebar.

**Auth required:** Yes

**Response:** `200 OK`

```json
{
  "conversation": { "conversation_id": "665f...2222", "title": "Trip planning",
    "created_at": "...", "updated_at": "...", "message_count": 2 },
  "messages": [
    { "message_id": "665f...aaa1", "conversation_id": "665f...2222", "role": "user",
      "kind": "text", "text": "Here is the school PDF", "tool": null, "result": null,
      "created_at": "...",
      "attachments": [
        { "attachment_id": "665f...f001", "filename": "term.pdf",
          "content_type": "application/pdf", "size_bytes": 48213, "status": "queued",
          "message_id": "665f...aaa1", "conversation_id": "665f...2222",
          "created_at": "..." }
      ] },
    { "message_id": "665f...aaa2", "role": "assistant", "kind": "result",
      "text": "Here's what I found.", "tool": "weather_current",
      "result": { "location": "London", "temperature_c": 18 },
      "created_at": "...", "attachments": [] }
  ]
}
```

**Errors:** `404 not_found` (unknown or not owned), `401 unauthorized`.

---

### `GET /api/chat/conversations/{conversation_id}/attachments`

All attachments uploaded in a conversation, newest-first. Unlike the
message-nested list in `GET /conversations/{id}`, this **includes attachments not
yet linked to a message** (`message_id: null`) — which is how the automation
composer uploads them. Fetch this on load to restore the file chips (and
thumbnails) after a reload or container restart.

**Auth required:** Yes

**Response:** `200 OK` — `{ "attachments": [ { …attachment… } ] }`.

**Errors:** `404 not_found` (unknown or not owned).

---

### `GET /api/chat/conversations/{conversation_id}/summary`

The conversation's rolling summary — key decisions, important facts, topics and
entities — regenerated in the background after each turn. Ideal for a
"conversation details" panel.

**Auth required:** Yes

**Response** `200 OK`**:**

```json
{
  "conversation_id": "665a…",
  "summary": "Planning a birthday party for Mia on Aug 3…",
  "key_decisions": ["Venue: the local park"],
  "important_facts": ["Mia turns 7"],
  "topics": ["birthday", "party planning"],
  "entities": ["Mia", "local park"],
  "updated_at": "2026-07-16T10:05:00+00:00"
}
```

**Errors:** `404 not_found` — either the conversation is unknown/not owned, **or**
no summary has been generated yet (brand-new or very short conversation). Treat a
404 as "no summary yet", not an error to surface.

---

### `GET /api/chat/conversations/{conversation_id}/retrieval-debug`

Transparency surface: which past conversations and long-term memories were
actually used to inform the most recent memory-aware reply in this conversation.
Read from what was stored on that assistant message at generation time — never
recomputed — so it reflects exactly what the model saw.

**Auth required:** Yes

**Response** `200 OK`**:**

```json
{
  "retrieved_context": [
    { "conversation_id": "…", "snippet": "…", "score": 0.82 }
  ],
  "memory_used": [
    { "memory_id": "…", "category": "family", "content": "Has a daughter, Mia" }
  ],
  "message_id": "665f…"
}
```

> If no memory-aware reply exists yet, returns `{ "retrieved_context": [], "memory_used": [] }` (still 200).

**Errors:** `404 not_found` (unknown or not owned conversation).

---

### `GET /api/chat/conversations/{conversation_id}/messages`

The messages of a conversation only (same nested-attachment shape as above),
paginated. Useful for lazy-loading a long history.

**Auth required:** Yes

**Query params:** `limit` (default 200, max 500), `offset` (default 0).

**Response:** `200 OK` — `{ "messages": [ ... ], "count": <total> }`.

**Errors:** `404 not_found`, `401 unauthorized`.

---

### `POST /api/chat/conversations/{conversation_id}/messages`

Appends a message to a conversation and links any uploaded attachments to it.
The client calls this for **both** the user's message and the assistant's reply
as they are rendered (the assistant text is composed client-side). Saving a
user message also sets the conversation title (if unset) and bumps its
`updated_at`.

**Auth required:** Yes

**Request (JSON body):**

| Field | Required | Description |
|---|---|---|
| `role` | Yes | `"user"` or `"assistant"`. |
| `text` | No | The message text. |
| `kind` | No | Render hint mirroring the client (`text` / `collecting` / `result`). |
| `tool` | No | The tool this message relates to (e.g. `weather_current`). |
| `result` | No | Object — the raw read-tool payload, so result cards re-render on reopen. |
| `attachment_ids` | No | Array of `attachment_id`s (from prior uploads) to attach to this message. Only attachments you own and that aren't already bound to another message are linked. |

**Response:** `201 Created` — the created message (same shape as in the
conversation detail, with its linked `attachments`).

**Errors:**

| Status | `error` | When |
|---|---|---|
| 400 | `bad_request` | `role` is not `user`/`assistant`, or `result` is not an object |
| 404 | `not_found` | Conversation unknown or not owned by the caller |
| 401 | `unauthorized` | Missing/invalid session |

---

### `DELETE /api/chat/conversations/{conversation_id}`

Deletes a conversation together with its messages and attachment files (owner
only).

**Auth required:** Yes

**Response:** `200 OK` — `{ "deleted": true, "conversation_id": "..." }`.

**Errors:** `404 not_found`, `401 unauthorized`.

---

> **Per-conversation context.** Pass a `conversation_id` in the body of
> [`POST /api/automation/collect`](#post-apiautomationcollect) so the assistant
> reads that conversation's own recent history before replying — it continues in
> context, avoids re-asking answered details, resolves references like "the PDF I
> uploaded earlier" (surfaced as `referenced_attachment` in the response), and
> returns follow-up `suggestions`. Context is scoped strictly to the given
> conversation, so conversations never leak into one another. The richer
> behaviour (natural continuation, suggestions) is best-effort and depends on the
> Gemini assist being configured; without it the flow still works and history is
> still stored.

---

## 13. All Tool Names Reference

These are the exact strings to use in `tool` fields for
`/api/automation/execute`, `/api/automation/approve`, and `action_config` in
workflows. The frontend can also discover this list dynamically via
`GET /api/automation/tools`.

| Tool Name | Mode | Description |
|---|---|---|
| `calendar_list_calendars` | read | List all calendars |
| `calendar_list_events` | read | List calendar events |
| `calendar_find_free_time` | read | Free/busy lookup |
| `calendar_create_event` | **write** | Create a calendar event |
| `calendar_update_event` | **write** | Update a calendar event |
| `calendar_cancel_event` | **write** | Delete/cancel a calendar event |
| `gmail_search_messages` | read | Search Gmail |
| `gmail_list_unread` | read | List unread emails |
| `gmail_read_message` | read | Read a single email |
| `gmail_create_draft` | **write** | Create a Gmail draft |
| `gmail_send_message` | **write** | Send an email |
| `tasks_list_task_lists` | read | List all task lists |
| `tasks_list_tasks` | read | List tasks |
| `tasks_create_task` | **write** | Create a task |
| `tasks_complete_task` | **write** | Mark a task as complete |
| `tasks_update_task` | **write** | Update a task |
| `tasks_delete_task` | **write** | Delete a task |
| `contacts_list_contacts` | read | List contacts |
| `contacts_search_contacts` | read | Search contacts |
| `contacts_create_contact` | **write** | Create a contact |
| `contacts_update_contact` | **write** | Update a contact |
| `contacts_delete_contact` | **write** | Delete a contact |
| `meet_create_meeting` | **write** | Create a Calendar event with Meet link |
| `maps_search_places` | read | Search places |
| `maps_place_details` | read | Get details for a place |
| `maps_get_directions` | read | Get directions |
| `maps_distance_matrix` | read | Distance/duration matrix |
| `weather_current` | read | Current weather |
| `weather_forecast` | read | Daily weather forecast |

---

## 14. Error Reference

All errors are JSON with at least an `error` key and usually a `message` key:

```json
{
  "error": "unauthorized",
  "message": "Sign in required."
}
```

| HTTP Status | `error` value | When it happens |
|---|---|---|
| `400` | `bad_request` | Missing required field in request body |
| `401` | `unauthorized` | Not signed in |
| `403` | `forbidden` | Missing Google OAuth scope |
| `404` | `not_found` / `unknown_service` | Workflow or service not found |
| `409` | `not_connected` | Google service not yet connected |
| `412` | `confirmation_required` | Write tool needs explicit approval |
| `429` | `rate_limited` | Too many requests (60/min for automation, 20/min for OAuth) |
| `502` | `upstream_error` | Google API returned an error |
| `503` | `disabled` / `oauth_not_configured` | Feature flag off or backend misconfigured |

**Error handling pattern:**

```ts
try {
  await api.post("/api/automation/approve", { tool, params });
} catch (e: any) {
  if (e.status === 401) {
    navigate("/login");
  } else if (e.status === 409) {
    showToast("Connect the Google service first.", "warning");
    navigate("/dashboard");
  } else {
    showToast(e.message || "Something went wrong.", "error");
  }
}
```

---

## 15. Complete Application Wiring Guide

This section describes how to build the full app from scratch using the APIs
above. Every page and what it does.

### Pages You Need

| Route | Page | What it does |
|---|---|---|
| `/` or `/login` | Login page | Sign-in button |
| `/dashboard` | Dashboard | Connection cards for all Google services |
| `/chat` or `/automate` | Automation chat | Main chat interface using `/collect` |
| `/workflows` | Workflows list | Saved workflow list |
| `/workflows/new` | Create workflow | Workflow builder |
| `/audit` | Audit log | History of all actions |

---

### Login Page

```
1. Show "Sign in with Google" button
2. On click: GET /api/auth/login/google → redirect to authorization_url
3. After redirect back (/dashboard?signed_in=1): GET /api/auth/me → store user in context
```

---

### Dashboard Page

```
1. GET /api/auth/me — redirect to /login if 401
2. GET /api/connections — render a card for each service
   - Show green "Connected" badge if connected
   - Show "Connect" button if not connected (and requires_oauth: true)
   - On "Connect" click: POST /api/connections/{service}/connect → redirect to authorization_url
   - On "Disconnect" click: POST /api/connections/{service}/disconnect → refresh connections
3. After OAuth redirect back (/dashboard?connected=calendar):
   - Show toast "Calendar connected!" → refresh connections
```

---

### Automation Chat Page (main feature)

This is the core of the app. Refer to [Section 7](#7-automation-apis--chat-flow) for
the full component example. Summary:

```
State machine:
  idle  →  [user types]  →  POST /collect (state: null)
    │
    ├── matched: false  →  show "I couldn't match that" message  →  idle
    │
    ├── complete: false  →  show questions  →  [user answers]
    │       POST /collect (state: prev.state)  →  (loop back)
    │
    └── complete: true  →  show preview panel (payload JSON)
            [user clicks "Approve and Run"]
            │
            ├── mode: "write"  →  POST /approve { tool, params: payload }
            └── mode: "read"   →  POST /execute { tool, params: payload }
                │
                └── show result  →  idle
```

**State you need to track:**

```ts
const [flow, setFlow] = useState<CollectResponse | null>(null);
// flow.complete     → whether to show preview
// flow.questions    → what to ask the user
// flow.collected    → what's already known (for display)
// flow.payload      → final params to send to approve/execute
// flow.state        → opaque blob — pass back to next /collect call
// flow.connected    → whether to disable the "Approve" button
```

---

### Workflows Page

```
1. GET /api/automation/workflows — list all workflows
2. For each workflow, show:
   - Name, goal, enabled/disabled badge
   - "Run" button → POST /api/automation/workflows/{id}/run
     - If outcome.mode === "write" and !outcome.executed → show preview + approve button
     - If succeeded → show result
   - "Edit" button → PATCH /api/automation/workflows/{id}
   - "Delete" button → DELETE /api/automation/workflows/{id}
3. "New Workflow" button → navigate to /workflows/new
```

---

### Create Workflow Page

```
Form fields:
  - name (required)
  - natural_language_goal (optional description)
  - action: pick a tool from GET /api/automation/tools
  - params: fill in the tool's input_schema fields
  - auto_confirm: checkbox (skip approval for write tools)

On submit: POST /api/automation/workflows { name, action_config: { tool, params, auto_confirm } }
```

---

### Audit Log Page

```
1. GET /api/audit/logs?limit=50
2. Render a table:
   - action_name | connector | request_summary | result_summary
   - confirmation_required badge | confirmed_by_user badge
   - created_at timestamp
```

---

### Auth Guard Pattern (protect all pages)

```tsx
// Wrap every protected page:
function ProtectedPage({ children }: { children: React.ReactNode }) {
  const { user, loading } = useAuth();
  if (loading) return <div>Loading...</div>;
  if (!user) return <Navigate to="/login" replace />;
  return <>{children}</>;
}

// In your router:
<Route path="/dashboard" element={<ProtectedPage><Dashboard /></ProtectedPage>} />
<Route path="/chat"      element={<ProtectedPage><AutomationChat /></ProtectedPage>} />
<Route path="/workflows" element={<ProtectedPage><Workflows /></ProtectedPage>} />
```

---

### Connection Guard Pattern (before running automations)

Before calling `/execute` or `/approve`, check that the required service is
connected. The `/collect` response already includes `connected: boolean` — use it:

```tsx
{flow?.complete && flow.connected === false && (
  <div className="warning">
    <p>This action needs Google {flow.tool?.split("_")[0]} connected.</p>
    <button onClick={() => navigate("/dashboard")}>Go to Dashboard</button>
  </div>
)}

<button
  onClick={approveAndRun}
  disabled={busy || flow?.connected === false}
>
  Approve and Run
</button>
```

---

## 16. Auth & Calendar (Epic E1)

Endpoints added by Epic E1 — Auth & Calendar Foundation. All calendar routes and
Microsoft connect require a session (cookie or `Authorization: Bearer <jwt>`).
Full per-ticket integration guides: [`documentation/epic/epic-1/`](documentation/epic/epic-1/README.md).

### Email / password auth (US-E1-API-1)

| Method | Path | Auth | Body |
|--------|------|------|------|
| POST | `/api/auth/register` | No | `{"email","password"}` (password ≥ 12 chars, not in HIBP) |
| POST | `/api/auth/login` | No | `{"email","password"}` |
| POST | `/api/auth/forgot-password` | No | `{"email"}` — always `200` (no user enumeration) |
| POST | `/api/auth/reset-password` | No | `{"token","new_password"}` |

`register` → `201 {"token","user","created":true}`. `login` → `200 {"token","user"}`.
Errors: `400 weak_password` / `400 breached_password`, `409 email_taken`,
`409 account_exists_use_oauth` (email belongs to a Google/Apple account),
`401 invalid_credentials`, `423 account_locked` (5 failures / 15 min),
`429` (5 req/min/IP). Passwords are Argon2id-hashed and never returned.

### Google (US-E1-API-2, hardened)

Unchanged surface (`GET /api/auth/login/google`, `POST /api/auth/google/mobile`,
`GET /api/google/oauth/callback`). Now PKCE **S256** on every flow, encrypted TTL
state, and the auth rate limit tightened to **5 req/min/IP**.

### Microsoft / Outlook (US-E1-API-3)

Microsoft Entra ID (Azure AD) OAuth 2.0, same security posture as Google: PKCE
**S256** on every request, Fernet-encrypted TTL-bounded `state`, and the client
secret only ever sent server→Microsoft (never to native). Two entry points share
one callback, distinguished by the `flow` carried inside the encrypted state.

| Method | Path | Auth | Notes |
|--------|------|------|-------|
| GET | `/api/auth/signin/microsoft` | No | **Continue with Microsoft** — creates or signs in a user. Returns `{"authorization_url"}`. Scopes: `openid email profile` only |
| GET | `/api/auth/login/microsoft` | **Yes** | **Connect Outlook** for the signed-in user. Returns `{"authorization_url"}`. Scopes add `Calendars.ReadWrite` (read + create/update/cancel) + `offline_access` |
| GET | `/api/microsoft/oauth/callback` | No | Microsoft redirect URI. Validates state (CSRF guard), redeems the code for **exactly** that flow's scopes, then branches |

Both `signin`/`login` accept an optional `return_to` (validated against allowed
origins, else `400 invalid_return_to`) and return `503 oauth_not_configured`
with a `missing_config` list when credentials are unset.

**Callback branching** (all redirects carry the outcome as query params, so the
SPA / mobile deep-link reads them off the URL):
- Sign-in flow → upserts the user by Microsoft `oid`/`sub`, issues a session, and
  redirects to `/dashboard?signed_in=1` (or `return_to?token=…` for mobile). If
  the id_token's email already belongs to a Google/password/Apple account it
  **links** Microsoft to it (`microsoft_subject_id`) rather than duplicating.
  Failures redirect with `auth_error=<slug>` (`no_id_token`, `invalid_id_token`,
  `token_exchange_failed`).
- Connect flow → stores the encrypted refresh token as a `provider="microsoft"`
  connected account and redirects with `connected=microsoft`. Failures use
  `connect_error=<slug>` (`invalid_state`, `token_exchange_failed`,
  `missing_code_or_state`).

`Calendars.ReadWrite` (Outlook Calendar now supports create/update/cancel and
Teams online meetings, not just reads); tokens encrypted at rest with the shared
`GOOGLE_TOKEN_ENCRYPTION_KEY` Fernet key. Graph calls are wrapped in a
10s-timeout circuit breaker. **Existing read-only connections must reconnect
Outlook Calendar once** to grant write. See
[E1-08 provider-aware routing](documentation/epic/epic-1/E1-08-provider-aware-automation-routing.md).

**Backend configuration.** Register the app in the **Microsoft Entra admin
center** (entra.microsoft.com) → *App registrations* — this is the Entra
equivalent of a Google Cloud OAuth client, and it is **free** (no Azure
subscription or payment method; app registration and Graph `Calendars.ReadWrite`
are not billable resources). Requires an *active* Entra tenant to register into.

- Platform **Web** (not SPA/Mobile — a confidential client that accepts the
  `client_secret`). Add the full redirect **URI** verbatim, path included:
  - Dev: `http://localhost:5000/api/microsoft/oauth/callback`
    (Microsoft permits plain `http` only for `localhost`)
  - Prod: `https://<your-domain>/api/microsoft/oauth/callback`
- Delegated Graph permissions: `openid`, `email`, `profile`, `offline_access`,
  `Calendars.ReadWrite` (exactly `DEFAULT_SCOPES`; `offline_access` is what yields
  the refresh token). All user-consentable — no admin consent required.
- Env vars (`backend/.env`; prod also sets these in `docker-compose.prod.yml`):
  `MICROSOFT_OAUTH_CLIENT_ID`, `MICROSOFT_OAUTH_CLIENT_SECRET` (secret **Value**,
  not Secret ID), `MICROSOFT_TENANT_ID` (`common` for any account, or a tenant id
  to lock to one org), `MICROSOFT_OAUTH_REDIRECT_URI`. No new encryption key —
  `GOOGLE_TOKEN_ENCRYPTION_KEY` is reused.

A redirect-URI mismatch between the portal and `MICROSOFT_OAUTH_REDIRECT_URI`
surfaces as `AADSTS50011` — the most common setup failure.

### Apple Sign-In (US-E1-API-4)

| Method | Path | Auth | Body |
|--------|------|------|------|
| POST | `/api/auth/apple/mobile` | No | `{"identity_token"}` from `expo-apple-authentication` |

Verifies the identity token against Apple's JWKS (aud=`APPLE_CLIENT_ID`).
→ `200 {"token","user","created"}`. Links to an existing account when the
verified email matches. Errors: `400 invalid_request`, `401 invalid_identity_token`,
`503 apple_not_configured`.

### iOS EventKit sync (US-E1-API-6)

| Method | Path | Auth | Body |
|--------|------|------|------|
| POST | `/api/calendar/ios-sync` | Yes | `{"events":[{"title","start_time","end_time","location?"}]}` |

Full-replace snapshot (soft-deletes the prior batch; re-sync never duplicates).
→ `200 {"synced":n,"provider":"ios"}`. `400 invalid_payload` / `400 invalid_event`
(validated before any write — no partial writes).

### Unified calendar feed (US-E1-API-5)

| Method | Path | Auth | Query |
|--------|------|------|-------|
| GET | `/api/calendar/events` | Yes | `start`, `end` (ISO 8601; optional, default 7-day window) |

Merges Google + Outlook + iOS events, deduped by `(start_time, title)` and sorted
by start. Canonical event shape:
`{"id","title","start_time","end_time","location","provider"}`.
→ `200 {"events":[...],"count":n}`. One provider failing still returns the others;
no connected calendars → `{"events":[],"count":0}`.

---

## 17. Daily Brief (Epic E3)

### Daily Brief (US-E3-API-1/-2/-3)

| Method | Path | Auth | Query |
|--------|------|------|-------|
| GET | `/api/brief/daily` | Yes | `date` (optional, `YYYY-MM-DD`; default: today in the user's timezone) |

The home-screen feed. Returns the target day's events plus, **for today**, a
personalised `greeting`, a `weather` snapshot, a `travel` (leave-by) plan for the
next located event, and derived `suggestions`.

Events are read through the same aggregator as `GET /api/calendar/events` and use
the identical shape (`{"id","title","start_time","end_time","location","provider"}`),
filtered to the target day and sorted by `start_time`. No connected calendar →
`events: []` with `200` (never an error). An external provider outage degrades
gracefully (that provider is skipped), so the brief never returns 5xx because a
third party is down.

**Enrichment fields (today only; `null` for past/future dates):**
- `greeting` (US-E3-API-3): time-of-day + the user's name + today's real event
  count, e.g. `"Good morning, Alex! You have 3 events today."` No name on the
  account → a name-less greeting (never `"Hi null"`); zero events → a "free day"
  phrasing.
- `weather` (US-E3-API-2): current conditions for the user's location. **`null`**
  when no location is known, `GOOGLE_MAPS_API_KEY` is unset, or the upstream call
  fails/times out — a `200` is always returned, never a `500`.
- `travel` (US-E3-API-2): a leave-by plan for the **next upcoming event that has a
  `location`**. `null` when there is no such event or the route call fails. No
  travel duration is ever fabricated.
- Weather and travel are **cached per user/day** (`BRIEF_CACHE_TTL_SECONDS`,
  default 900s) so a second brief load in the window is served from cache and
  hits the `<800ms` P95 target.

**Request**

```bash
curl -H "Authorization: Bearer $TOKEN" http://localhost:5000/api/brief/daily
# optional explicit day:
curl -H "Authorization: Bearer $TOKEN" "http://localhost:5000/api/brief/daily?date=2026-07-11"
```

**Response** `200` (today, enriched)

```json
{
  "date": "2026-07-11",
  "events": [
    {
      "id": "abc123",
      "title": "Board meeting",
      "start_time": "2026-07-11T14:00:00Z",
      "end_time": "2026-07-11T15:00:00Z",
      "location": "HQ Tower",
      "provider": "google"
    }
  ],
  "weather": { "location": "19.0,72.8", "condition": "Cloudy", "temperature_c": 24.0, "precipitation_chance_percent": 20 },
  "travel": { "destination": "HQ Tower", "summary": "Leave by 1:20 PM to arrive comfortably.", "distance_km": 12.4 },
  "greeting": "Good afternoon, Alex! You have 1 event today.",
  "suggestions": ["Leave by 1:20 PM to arrive comfortably."],
  "termReminders": [
    { "family_member_id": "665b…", "child_name": "Jamie", "label": "Autumn Term", "start_date": "2026-09-01", "end_date": "2026-10-23", "days_until": 12 }
  ]
}
```

`weather`/`travel`/`greeting` remain `null` (not omitted) when unavailable, so a
client can null-check to show or hide each card.

`termReminders` (Epic E8) lists each child's school term dates whose start or end
falls within the next 14 days — one entry per upcoming term, sorted soonest-first
by `days_until` (the day-count to the nearer in-window date). It is a
checked-but-empty list `[]` (never `null`) when no child has an upcoming term.

**Errors**

| Situation | HTTP | Body |
|-----------|------|------|
| No / invalid token | 401 | `{"error":"unauthorized","message":"Sign in required."}` |
| Malformed `date` (not `YYYY-MM-DD`) | 400 | `{"error":"bad_request","message":"'date' must be an ISO date (YYYY-MM-DD)."}` |

### Full Daily Brief (Epic E3)

| Method | Path | Auth | Query |
|--------|------|------|-------|
| GET | `/api/brief` | Yes | `date` (optional, `YYYY-MM-DD`; default: today in the user's timezone) |

The complete, intelligent home-screen overview. It combines **calendar, tasks,
reminders, read-only email, weather, travel, a personalised greeting, a natural-
language summary, and data-driven suggestions** into one response. It supersedes
`/api/brief/daily` (which remains for backward compatibility with the events-only
MVP); new clients should use `/api/brief`.

**Design guarantees**

- **Always valid JSON, always 200 on success.** Every section is best-effort: a
  missing provider, missing location, or an upstream error/timeout degrades *that
  section* to an empty list / `null` — the endpoint never returns a partial body
  or a 5xx because a third party is slow or down. Only auth (401) and a malformed
  `date` (400) are non-200.
- **Concurrent.** Independent sections (calendar, weather, tasks, email,
  reminders) are fetched in parallel on a thread pool; travel runs once the
  calendar result is in. A per-section wall-clock budget
  (`BRIEF_SECTION_TIMEOUT_SECONDS`, default 6s) drops any section slower than the
  budget rather than letting it block the whole brief.
- **Cache discipline.** `weather` and `travel` reuse the per-user/day cache
  (`BRIEF_CACHE_TTL_SECONDS`, default 900s). `calendar`, `tasks`, and unread
  `importantEmails` are **never cached** — always fetched fresh.
- **Read-only email.** The email section never sends, drafts, labels, or modifies
  mail. It only summarises mail already synced into the knowledge base.
- **Never hallucinates.** The greeting, summary, and suggestions are composed
  deterministically from the data actually present — no LLM, no invented counts,
  meetings, or travel times.

**Response envelope** (keys always present, in this order):

| Field | Type | Notes |
|-------|------|-------|
| `date` | string | Target day, `YYYY-MM-DD`. |
| `greeting` | string | Time-of-day + name + a data-driven context line (busy day / next meeting in N min / free afternoon). |
| `weather` | object \| null | Current conditions (today only). |
| `travel` | object \| null | Leave-by plan for the next located event (today only). |
| `calendar` | array | Today's events, enriched + chronologically sorted (see below). |
| `tasks` | array | To-do items across Google Tasks + Microsoft To Do, **overdue-first**. |
| `reminders` | array | Time-bound commitments (missed / today / upcoming). |
| `importantEmails` | array | Read-only digest of important recent mail, grouped. |
| `summary` | string | One–two plain-English sentences describing the day. |
| `suggestions` | array of string | Actionable, each backed by real data. |
| `topSuggestion` | object \| null | The single AI-ranked suggestion from the Generic Suggestion Engine (Epic E4, §25) — additive; `null` when no rule fires. Distinct from `suggestions` above (E3's own deterministic one-liners). |

**Calendar item fields:** `id`, `title`, `start_time`, `end_time`, `all_day`
(bool), `duration_minutes` (int \| null; null for all-day), `location`,
`meeting_link` (first video link present, else null), `attendees` (array; empty
when the provider didn't supply them — never fabricated), `priority`, `status`,
`cancelled` (bool — cancelled events are flagged, not dropped), `recurring`
(bool), `provider`.

**Task item fields:** `id`, `title`, `due`, `status`, `completed` (bool),
`overdue` (bool), `bucket` (`overdue`\|`today`\|`upcoming`\|`pending`\|`completed`),
`provider`. Completed tasks are capped so the brief stays a brief.

**Reminder item fields:** `label`, `due` (`YYYY-MM-DD`), `bucket`
(`missed`\|`today`\|`upcoming`), `source`, `recurring` (bool),
`knowledge_item_id`. Derived from extracted deadlines / action-item due dates
(this product has no standalone reminder store — a "remind me" request is a short
calendar event; see *Known limitations*).

**Weather fields:** `location`, `temperature_c`, `feels_like_c`,
`humidity_percent`, `condition`, `wind_kph`, `wind_direction`,
`precipitation_chance_percent`, `uv_index`, `summary`. Fields the provider omits
are `null`.

**Travel fields:** `origin`, `destination`, `distance_km`, `duration_text`,
`duration_seconds`, `traffic_aware`, `heavy_traffic`, `arrive_by`, `leave_by`,
`buffer_minutes`, `weather`, `summary`, `suggestions`.

**`importantEmails` grouping:** an array of
`{group, label, count, emails[]}` for each non-empty group, in priority order:
`meeting_invitations`, `approvals`, `invoices`, `high_priority`,
`action_required`, `other_unread`. Only recent (7-day lookback), important mail
appears — the whole inbox is never dumped — and each group is capped at 5. Each
email: `{title, from, received_at, priority, unread, reason, knowledge_item_id}`.

**Request**

```bash
curl -H "Authorization: Bearer $TOKEN" http://localhost:5000/api/brief
# explicit day:
curl -H "Authorization: Bearer $TOKEN" "http://localhost:5000/api/brief?date=2026-07-18"
```

**Response** `200` (today, fully populated)

```json
{
  "date": "2026-07-18",
  "greeting": "Good morning, Alex! “Board meeting” starts in 40 minutes.",
  "weather": { "location": "Edinburgh", "temperature_c": 14, "condition": "Light rain", "precipitation_chance_percent": 70, "humidity_percent": 80, "wind_kph": 12, "uv_index": 2, "summary": "The weather of Edinburgh is 14°C and light rain (humidity 80%, 70% chance of rain)." },
  "travel": { "destination": "HQ Tower", "distance_km": 12.4, "duration_text": "28 mins", "leave_by": "2026-07-18T08:30:00Z", "heavy_traffic": true, "summary": "I'd recommend leaving by 8:30 AM to arrive comfortably." },
  "calendar": [
    { "id": "abc123", "title": "Board meeting", "start_time": "2026-07-18T09:00:00Z", "end_time": "2026-07-18T10:00:00Z", "all_day": false, "duration_minutes": 60, "location": "HQ Tower", "meeting_link": null, "attendees": [], "priority": null, "status": "confirmed", "cancelled": false, "recurring": false, "provider": "google" }
  ],
  "tasks": [
    { "id": "t1", "title": "Submit quarterly report", "due": "2026-07-15T00:00:00Z", "status": "needsAction", "completed": false, "overdue": true, "bucket": "overdue", "provider": "google" }
  ],
  "reminders": [
    { "label": "Renew licence", "due": "2026-07-18", "bucket": "today", "source": "microsoft_todo", "recurring": false, "knowledge_item_id": "665f…" }
  ],
  "importantEmails": [
    { "group": "approvals", "label": "Approval requests", "count": 1, "emails": [ { "title": "Please approve the budget", "from": "Finance", "received_at": "2026-07-17T16:00:00Z", "priority": "high", "unread": true, "reason": "Awaiting your approval", "knowledge_item_id": "665a…" } ] }
  ],
  "summary": "You have 1 meeting today, starting with Board meeting at 9:00 AM, 1 task overdue and 1 open task in total, and 1 email worth your attention. I'd recommend leaving by 8:30 AM to arrive comfortably.",
  "suggestions": [
    "Rain is likely today — keep an umbrella handy and allow extra travel time.",
    "I'd recommend leaving by 8:30 AM to arrive comfortably.",
    "Clear 1 overdue task first.",
    "Review 1 important email in your inbox."
  ]
}
```

**Errors**

| Situation | HTTP | Body |
|-----------|------|------|
| No / invalid token | 401 | `{"error":"unauthorized","message":"Sign in required."}` |
| Malformed `date` (not `YYYY-MM-DD`) | 400 | `{"error":"bad_request","message":"'date' must be an ISO date (YYYY-MM-DD)."}` |

**Known limitations**

- **Reminders** are derived from extracted deadlines and action-item due dates on
  synced knowledge (mail/notes/tasks); there is no standalone reminder entity in
  the product. A user-created "remind me" is stored as a short calendar event and
  therefore appears under `calendar`, not `reminders`.
- **Email** (`importantEmails`) reflects mail already synced into the knowledge
  base; it does not perform a live inbox fetch, so very-recently-arrived mail
  appears once the background sync has ingested it.
- **Calendar** enrichment surfaces `attendees` / `meeting_link` / `priority` only
  when the underlying provider feed includes them; they are never fabricated.
- **`travel` is null until an upcoming event has a location.** The brief never
  invents a destination. Chat destination-aware travel (`place_confirm` →
  optional `calendar_update_event`) is how a place gets onto the event; then
  `_next_travel` plans leave-by / traffic and merges those tips into
  `suggestions` (alongside weather lines such as rain / umbrella). See §7
  *Destination-aware travel*.
- **Leave-by without a named place in chat** (`when should I leave for my next
  meeting?`) still uses `travel_plan_trip` and anchors to the next event that
  already has a location — same planner as the brief.

---

## 18. Async Jobs API

The synchronous chat routes (`/collect`, `/execute`) hold the HTTP request open
while a ~20-second Gemini call runs. The **async job** surface lets the client
fire-and-poll instead: kick off the work, get a `job_id`, then poll or stream its
progress. Jobs are created by `POST /api/automation/collect/async` (and,
internally, by the streaming chat path).

**Every job is scoped to the current user** — you can only see or cancel your
own jobs.

### The job object

Returned by every endpoint below (and as the `202` body of `/collect/async`):

```json
{
  "job_id": "665f…",
  "kind": "collect",              // "collect" | "chat" | "orchestrate"
  "conversation_id": "665a…",
  "status": "running",            // queued | running | completed | failed | cancelled
  "progress": 40,                 // 0–100
  "result": null,                 // the /collect-shaped envelope once "completed"
  "error": null,                  // message when "failed"
  "retry_count": 0,
  "created_at": "2026-07-16T10:00:00+00:00",
  "started_at": "2026-07-16T10:00:01+00:00",
  "finished_at": null
}
```

### `GET /api/jobs/{job_id}`

Current status/progress/result/error for one job. Poll this every ~1s until
`status` is a terminal value (`completed`, `failed`, `cancelled`).

**Auth required:** Yes

**Response:** `200 OK` — the job object above. `404 not_found` if unknown or not owned.

### `DELETE /api/jobs/{job_id}`

Request cancellation. The worker stops cooperatively between steps; a job that
has already finished is returned unchanged.

**Auth required:** Yes

**Response** `200 OK`**:**

```json
{ "cancelled": true, "job_id": "665f…", "status": "cancelled" }
```

`404 not_found` if unknown or not owned.

### `GET /api/jobs/{job_id}/stream`

SSE relay of a job's progress. Reads the authoritative status from the DB first
(so a client connecting **after** completion still receives the result), then
tails Redis pub/sub for the live portion. If streaming is unavailable (Redis
down), it falls back to the stored terminal state.

**Auth required:** Yes

**Response:** `text/event-stream`

| `event:` | `data:` payload |
|---|---|
| `status` | The full job object (sent first, then on progress updates) |
| `done` | Job object — terminal, `status: "completed"` |
| `error` | Job object — terminal, `status: "failed"` |
| `cancelled` | Job object — terminal, `status: "cancelled"` |
| `finished` | `{ "status": "…" }` — always last; close the stream |

```ts
const es = new EventSource(`${BASE}/api/jobs/${jobId}/stream`, { withCredentials: true });
es.addEventListener("status", e => setJob(JSON.parse(e.data)));
es.addEventListener("done",   e => { setJob(JSON.parse(e.data)); });
es.addEventListener("finished", () => es.close());
```

> Heartbeat: the server emits a `: keep-alive` comment line every
> `SSE_HEARTBEAT_SECONDS` (default 15) to hold the connection open.

---

## 19. Orchestrator API (Multi-Task)

When one message contains several actions ("book a meet with Sam **and** add it
to my calendar **and** text me the address"), the orchestrator splits it into N
ordered tasks, infers dependencies, and runs them in ready batches. Single-action
messages fall back to the normal `/collect` flow.

### Run and task lifecycle

**Run status:** `planning` → `running` → (`awaiting_confirmation` | `awaiting_input`) → `done`

**Task status:** `pending` · `running` · `awaiting_confirmation` · `awaiting_input`
· `done` · `failed` · `skipped`

### The run object

Returned by every endpoint below:

```json
{
  "run_id": "665d…",
  "conversation_id": "665a…",
  "message": "book a meet with Sam and add it to my calendar",
  "status": "awaiting_input",
  "tasks": [
    {
      "id": "t1",
      "summary": "Create a Google Meet with Sam",
      "tool": "meet_create",
      "depends_on": [],
      "status": "awaiting_input",
      "result": null,
      "error": null,
      "sensitive": false,
      "questions": ["Who should be invited?"],
      "ask": "Who should I invite to the meeting?"
    }
  ],
  "created_at": "2026-07-16T10:00:00+00:00",
  "updated_at": "2026-07-16T10:00:02+00:00"
}
```

`questions`/`ask` are present only while a task is `awaiting_input`.

### `POST /api/automation/orchestrate`

Entry point. Splits the message and runs the first ready batch.

**Auth required:** Yes · **Rate limited**

**Request:**

```json
{ "message": "book a meet with Sam and add it to my calendar", "conversation_id": "665a…" }
```

**Response:**
- `201 Created` — the run object (multi-task path). Then poll `/continue`.
- `200 OK` — `{ "single_task": true }` when the message names only one action:
  fall back to `POST /api/automation/collect` unchanged.

### `POST /api/automation/orchestrate/{run_id}/continue`

Advance the run by one ready batch. Poll every few hundred ms until
`status === "done"`.

**Auth required:** Yes · **Rate limited**

**Response:** `200 OK` — the run object. `404 not_found` if unknown or not owned.

### `POST /api/automation/orchestrate/{run_id}/confirm`

Approve or decline one sensitive task (delete/cancel/etc.) that has paused the
run (`status: "awaiting_confirmation"`).

**Auth required:** Yes · **Rate limited**

**Request:**

```json
{ "task_id": "t2", "approve": true }
```

**Response:** `200 OK` — the run object. Errors: `400 bad_request` (missing
`task_id` or an integration error), `404 not_found`.

### `POST /api/automation/orchestrate/{run_id}/provide`

Supply the missing detail for a task paused at `awaiting_input`. The task keeps
everything it already knew (date, time, title); only the gap is filled from
`answer`. If the answer still leaves a required field open, the task stays
`awaiting_input` and asks for the remainder.

**Auth required:** Yes · **Rate limited**

**Request:**

```json
{ "task_id": "t1", "answer": "Sam Rivera (sam@example.com)" }
```

**Response:** `200 OK` — the run object. Errors: `400 bad_request` (missing
`task_id`/`answer`, or an integration error), `404 not_found`.

---

## 20. Location API

The client pings the device position here (on a significant move or interval);
the assistant reads it everywhere else so it never has to ask "where are you?".
Only the **latest** fix is stored — not a track — as a deliberate privacy choice.

### `POST /api/location/ping`

Store the user's latest device location.

**Auth required:** Yes

**Request:**

```json
{ "lat": 51.5074, "lng": -0.1278, "accuracy": 12, "timezone": "Europe/London" }
```

> Also accepts `latitude`/`longitude`, `accuracy_m`, and `captured_at`/`at`. A
> malformed body is a **no-op, not an error** (400 only when coordinates are
> missing/out of range) — so a flaky GPS reading never breaks the tracking loop.

**Response** `200 OK`**:**

```json
{ "ok": true, "location": { "lat": 51.5074, "lng": -0.1278, "…": "…" } }
```

`400 invalid_location` if coordinates were missing or out of range.

### `GET /api/location`

The live user context the assistant reasons over.

**Auth required:** Yes

**Response** `200 OK`**:**

```json
{
  "available": true,
  "lat": 51.5074,
  "lng": -0.1278,
  "coords": "51.5074,-0.1278",
  "accuracy_m": 12,
  "address": "Westminster, London, UK",
  "city": "London",
  "country": "UK",
  "timezone": "Europe/London",
  "age_seconds": 120,
  "is_fresh": true,
  "updated_at": "2026-07-16T10:00:00+00:00"
}
```

> A user who has never shared location gets `{ "available": false }`.

### `DELETE /api/location`

Forget the stored location (user turned tracking off).

**Auth required:** Yes

**Response:** `200 OK` — `{ "ok": true, "cleared": true }`.

---

## 21. Memory API

Long-term memory: the stable facts the assistant remembers about a user. Most
memories are proposed **automatically** after a turn; these endpoints are the
transparency + manual-override surface where a user can see, correct, or remove
what's been inferred. Note the prefix is under `/api/chat/memory`.

### The memory object

```json
{
  "memory_id": "665e…",
  "category": "family",
  "content": "Has a daughter named Mia, born 2019",
  "confidence_score": 0.9,
  "source": "inferred",          // "inferred" (auto) | "user" (manual)
  "status": "active",
  "created_at": "2026-07-16T10:00:00+00:00",
  "updated_at": "2026-07-16T10:00:00+00:00"
}
```

### `GET /api/chat/memory`

List the user's memories.

**Auth required:** Yes

**Query params:** `category` (optional filter).

**Response:** `200 OK` — `{ "memories": [ { …memory… } ] }`.

### `POST /api/chat/memory`

Create a memory manually.

**Auth required:** Yes

**Request:**

```json
{ "category": "preferences", "content": "Prefers morning appointments" }
```

**Response:** `201 Created` — the memory object. `400 bad_request` if `category`
or `content` is missing.

### `PATCH /api/chat/memory/{memory_id}`

Edit a memory's `category` and/or `content` (blank values are ignored).

**Auth required:** Yes

**Request:**

```json
{ "content": "Prefers late-morning appointments" }
```

**Response:** `200 OK` — the updated memory object. `404 not_found` if unknown or
not owned.

### `DELETE /api/chat/memory/{memory_id}`

Delete a memory.

**Auth required:** Yes

**Response:** `200 OK` — `{ "deleted": true, "memory_id": "665e…" }`.
`404 not_found` if unknown or not owned.

---

## 22. Profile API

The household profile — one per user — holds the context every personalisation
feature reads (Daily Brief greeting, gift reminders, term dates) plus the
locale/country/postcode used for weather and formatting. All routes are scoped to
the signed-in user.

### The profile object

```json
{
  "id": "665f…",
  "display_name": "Lucy",
  "partner_name": "Sam",
  "country_code": "GB",
  "postcode": "EH1 1AA",
  "locale": "en-GB",
  "created_at": "2026-07-17T10:00:00+00:00",
  "updated_at": "2026-07-17T10:05:00+00:00",
  "exists": true
}
```

`exists` distinguishes a saved profile from the default returned before onboarding
(see below).

### `GET /api/profile`

The user's profile. **Side-effect free** — if none has been saved yet it returns a
default (seeded from the account) with `"exists": false` and `"id": null`, rather
than a 404 or a phantom write. The client's first `PUT` is what persists a row.

**Auth required:** Yes

**Response:** `200 OK` — the profile object (with `exists: false` and default
`country_code: "GB"` / `locale: "en-GB"` when none is saved yet).

### `PUT /api/profile`

Create or update the profile (idempotent upsert into the single per-user row).
`display_name` is **required**; the other fields are applied when present
(`partner_name`/`postcode` accept `""` to clear). Validation runs to completion
before any write, so an invalid payload is rejected wholesale — **never a partial
save**.

**Auth required:** Yes

**Request:**

```json
{
  "display_name": "Lucy",
  "partner_name": "Sam",
  "country_code": "GB",
  "postcode": "EH1 1AA",
  "locale": "en-GB"
}
```

> `country_code` is validated against the ISO 3166-1 alpha-2 list (a real code, not
> just two letters — `"XX"` is rejected) and normalised to uppercase. `postcode` is
> validated **loosely per country** (a UK shape check for `GB`, a short-alphanumeric
> check elsewhere) — it is stored raw, not geocoded. `locale` must look like
> `en-GB`. Unset `country_code`/`locale` default to `GB`/`en-GB`.

**Response:** `200 OK` — the saved profile object (`exists: true`).

**Errors:**

| Status | `error` | When |
|---|---|---|
| 400 | `validation_error` | Missing `display_name`, invalid `country_code`/`locale`/`postcode`. Carries a `details` map, e.g. `{"country_code": "Must be a valid ISO 3166-1 alpha-2 country code."}` |
| 401 | `unauthorized` | Missing/invalid session |

---

## 23. Family Members API

The people in a user's household — children (with `date_of_birth` and `school`) and
a partner. Removal is a **soft delete**: a removed member is retained (stamped
`deleted_at`) and excluded from the default list, not physically erased.

### The family-member object

```json
{
  "id": "665a…",
  "name": "Sam",
  "relationship": "child",
  "date_of_birth": "2018-05-01",
  "school": "Oak Primary",
  "created_at": "2026-07-17T10:00:00+00:00",
  "updated_at": "2026-07-17T10:00:00+00:00"
}
```

### `GET /api/family-members`

All of the user's non-deleted family members, oldest first.

**Auth required:** Yes

**Response:** `200 OK` — `{ "family_members": [ { …member… } ] }` (empty array when
none).

### `POST /api/family-members`

Add a family member. `name` is required; `relationship` defaults to `"child"`;
`date_of_birth` and `school` are optional.

**Auth required:** Yes

**Request:**

```json
{ "name": "Sam", "relationship": "child", "date_of_birth": "2018-05-01", "school": "Oak Primary" }
```

> `date_of_birth` is ISO `YYYY-MM-DD` and cannot be in the future.

**Response:** `201 Created` — the family-member object.

**Errors:** `400 validation_error` (missing `name`, malformed/future `date_of_birth`)
with a `details` map.

### `PATCH /api/family-members/{member_id}`

Partially update a member (owner only). Any subset of `name`, `relationship`,
`date_of_birth`, `school`.

**Auth required:** Yes

**Response:** `200 OK` — the updated member. `400 validation_error` on bad input;
`404 not_found` if unknown or owned by another user.

### `DELETE /api/family-members/{member_id}`

Soft-delete a member (stamps `deleted_at`; the row is retained and excluded from
future lists).

**Auth required:** Yes

**Response:** `200 OK` — `{ "deleted": true, "id": "665a…" }`. A repeat delete (or an
unknown/other-user id) returns `404 not_found`.

---

## 24. Account Erasure API

GDPR / ICO-Children's-Code data-erasure (CAT 12, US-E2-API-3). Distinct from the
soft-delete used for ordinary family-member removal — this is a genuine, permanent
**hard delete**.

### `DELETE /api/profile/erasure`

Permanently erase the signed-in user's personal/household data.

**Authentication:** required. Requests without a valid session (cookie or
`Authorization: Bearer <token>`) receive `401 Unauthorized` before any body handling.

**Verification (identity re-confirmation).** The request must re-confirm the caller's
identity before the irreversible delete. Because identity can be a password *or* an
OAuth provider, the required proof depends on the account type:

- **Password accounts** (`password_hash` set) supply their password, validated with the
  shared `verify_password` (Argon2id) helper:

  ```json
  { "password": "user_password" }
  ```

  A missing/incorrect password returns `403 Forbidden` with the exact body
  `{"error": "Password verification failed."}` and **nothing is deleted**.

- **OAuth-only accounts** (Google/Microsoft/Apple sign-in, no `password_hash`) re-confirm
  by re-typing their own account email (matched case-insensitively). The session cookie
  already proves the OAuth login; the typed email is the deliberate "yes, really" step:

  ```json
  { "confirm_email": "user@example.com" }
  ```

  A missing/mismatched email returns `403 Forbidden` with the exact body
  `{"error": "Email confirmation failed."}` and **nothing is deleted**.

> **Design decision — dual verification.** Right-to-erasure must work for **every**
> user, so verification adapts to the account type rather than assuming a password
> exists. Password accounts prove identity with their password; OAuth-only accounts
> (which have no `password_hash`) prove it by re-typing their account email over an
> already-authenticated session. The password branch is authoritative when a
> `password_hash` is present — a typed email is never a substitute for it.

**Hard delete.** On success it hard-deletes **every** document owned by the user across
a data-driven collection list, and removes any file it stored on disk. Every
user-generated personal record is covered — currently:

| Collection | Model | Notes |
|---|---|---|
| `conversation_embeddings` | `ConversationEmbedding` | Mongo bookkeeping row for a conversation's vector (the vector itself is purged from Qdrant separately, below). |
| `chat_attachments` | `ChatAttachment` | The Mongo row **and** the uploaded file on disk (best-effort `os.remove`; an already-missing file is not an error). |
| `chat_messages` | `ChatMessage` | Every message in every conversation. |
| `conversation_summaries` | `ConversationSummary` | Rolling per-conversation summary used for semantic retrieval. |
| `conversations` | `Conversation` | The conversation shell itself. |
| `orchestration_runs` | `OrchestrationRun` | Multi-task orchestrator run state (the user's original message + decomposed tasks). |
| `async_jobs` | `AsyncJob` | Queued/completed background chat/collect/orchestrate jobs (request payload + result). |
| `user_memories` | `UserMemory` | Long-term extracted personal facts ("prefers TypeScript", etc.). |
| `user_locations` | `UserLocation` | The latest known device location fix. |
| `automation_workflows` | `AutomationWorkflow` | Saved automations (name, natural-language goal, trigger/action config). |
| `ios_synced_events` | `IosSyncedEvent` | Device calendar events pushed up from iOS EventKit. |
| `audit_logs` | `AuditLog` | Per-action connector audit trail (already redacted, but still user-scoped — erased for completeness). |
| `brief_cache` | `BriefCache` | Cached Daily Brief weather/travel lookups. |
| `knowledge_items` | `KnowledgeItem` | Synced mail/calendar/contacts/tasks/notes knowledge base entries. |
| `sync_states` | `SyncState` | Per-source incremental-sync cursor state. |
| `persons` | `Person` | Cross-app knowledge graph: people entities. |
| `projects` | `Project` | Cross-app knowledge graph: project entities. |
| `organisations` | `Organisation` | Cross-app knowledge graph: organisation entities. |
| `entity_links` | `EntityLink` | Cross-app knowledge graph: edges between the above. |
| `profiles` | `Profile` | The household profile. |
| `family_members` | `FamilyMember` | **All** members, including soft-deleted ones and children's records (with `date_of_birth`) — full severity, no soft-retention. |
| `suggestions` | `Suggestion` (US-E4-API-1) | Proactive suggestions — erased for completeness. |
| `activity_logs` | `ActivityLog` (US-E5-API-1) | User-facing "TALO did X for me" trust feed — erased for completeness. |

The cascade is generic: each entry is a `(Model, owner-field)` pair, so future
user-owned collections join by adding one line — no route change. Collections whose
model is not present in the codebase are **skipped silently**; their absence never
fails the endpoint. Collections are erased in dependent-before-parent order (e.g. a
conversation's messages/summary/embedding before the conversation shell itself) —
belt-and-braces given Mongo enforces no foreign keys of its own.

**Vector storage.** The user's Qdrant vectors (both conversation-memory and
knowledge-base points) are purged via `vector_search_service.delete_user()` — the
Mongo bookkeeping rows above (`conversation_embeddings`, `knowledge_items`) only
remove the *pointer*, not the vector itself, so both steps run.

**Transaction safety.** This deployment runs MongoDB standalone (no replica set), so
multi-document ACID transactions are not available. Each collection above is erased
independently and **best-effort**: a failure deleting one collection is logged (with
no PII — collection name and row count only) and does not abort the rest, so a
transient failure in one collection never blocks erasure of any other. The endpoint
is safe to call more than once — every collection is already empty on a second call,
so it simply records zero counts.

**Children's data (CAT 12).** `FamilyMember` records may contain a child's
`date_of_birth`. These are **permanently deleted** — never soft-deleted or retained —
as this endpoint represents a CAT 12 compliant erasure request.

**Intentionally preserved.** `ConnectedAccount` (OAuth connection records, including
encrypted refresh tokens) and the `User` login record itself are **not** erased by
this endpoint — see "User record retained" below. No Google/Microsoft token revocation
is performed here either; that belongs to the separate `/api/connections` disconnect
flow.

**Audit record.** Exactly **one** non-personal audit record is written to the separate
`erasure_audits` collection after deletion. It contains **no PII**: the user is
recorded only as a **salted SHA-256 hash** of their id, alongside the event name,
per-collection delete counts, and a timestamp. Name, email, DOB, profile and phone are
never stored.

```json
{
  "event": "account_erased",
  "hashed_user_id": "9f4c…(sha256 hex)…",
  "deleted_counts": {
    "conversations": 4, "chat_messages": 37, "chat_attachments": 2,
    "user_memories": 5, "profiles": 1, "family_members": 3
  },
  "erased_at": "2026-07-17T12:00:00+00:00"
}
```

(abbreviated — every collection in the table above appears as a key, including any
that deleted zero rows.)

**Session invalidation (implemented).** After a successful erasure, **all active
sessions are invalidated**. The app uses stateless JWTs whose payload carries a
`sepoch` (session-epoch) claim checked against `User.session_epoch` on every request
(see `app/auth/session.py`). Erasure increments `session_epoch`, so every previously
issued token — including the one used for the erasure call — `401`s on its next
request. This is true invalidation, so no "stateless limitation" caveat applies.

**User record retained (out of scope).** The `User` login record is **not** deleted —
the GitLab issue explicitly places it outside scope. The only write made to the `User`
document is the `session_epoch` increment (the invalidation mechanism, not erasure of
identity/PII). After erasure the user can still sign in to an emptied account. Future
anonymisation of the `User`/connected-account records is a documented follow-up task.

**Response:** `200 OK`

```json
{
  "success": true,
  "message": "Account data erased successfully."
}
```

**Errors:**

| Status | Body | When |
|---|---|---|
| 401 | `{"error": "unauthorized", …}` | Missing/invalid session. |
| 403 | `{"error": "Password verification failed."}` | Password missing or incorrect (also OAuth-only accounts with no password). |
| 500 | `{"error": "internal_error", …}` | Unexpected server error (project-wide handler). |

---

## 25. Suggestion Engine & Lifecycle API (Epic E4)

A proactive-suggestion layer: rule plugins (`app/automation/suggestion_rules/`)
each independently inspect the same read-only data the Daily Brief already
assembles (calendar, tasks, weather, travel, important email, family members)
and propose a candidate suggestion; the engine
(`app/automation/suggestion_engine.py`) collects every firing candidate,
AI-ranks and personalises the winner (Gemini, with a deterministic
priority-based fallback when AI is unavailable), and saves it. **Purely
additive**: it never executes calendar/email/task actions, and it never
changes the behaviour of any existing CRUD/read endpoint.

**One suggestion surfaces per Daily Brief load** — see `topSuggestion` on
`GET /api/brief` (§17), which is `null` whenever no rule fires or the engine
degrades on any failure.

### Lifecycle

```
generated → displayed → viewed → accepted → completed
        ↘ dismissed          ↘ snoozed → (resurfaces once due) → displayed/viewed/…
                              ↘ expired
```
Every transition not shown above is rejected with `409 invalid_transition`
rather than a silent no-op (e.g. dismissing an already-`completed`
suggestion). `archived` is a separate, orthogonal flag (like `deleted_at`
elsewhere in this codebase) — it hides a suggestion from the default list
view from **any** status, terminal or not.

### `POST /api/suggestions/generate`

Runs the suggestion engine now against a freshly-built brief context and
returns the winner (or `null`). The Daily Brief also runs this itself on
every load via its own `topSuggestion` field — this endpoint is the
manual/on-demand trigger.

**Response `200`:** `{"suggestion": {...} | null}`

### `GET /api/suggestions`

This user's suggestions, newest first. Resurfaces any `snoozed` suggestion
whose `snoozed_until` has passed (flips it to `displayed`) before returning.

**Query:** `status` (optional, filter to one lifecycle status) ·
`include_archived` (optional, `true` to include archived suggestions —
excluded by default).

**Response `200`:** `{"suggestions": [{...}, ...]}`

### `POST /api/suggestions/<id>/view` · `/accept` · `/complete` · `/dismiss` · `/expire` · `/archive`

Each transitions the suggestion (or, for `archive`, sets `archived_at`) and
returns the updated suggestion. `complete` is only valid from `accepted`
(mirrors the model's allowed-transitions table). `accept` and `complete` are
suggestion **outcomes** (Epic E5) — each also records an entry in the
user-facing Activity Log (§26), linked by `suggestion_id`; the other
transitions (`view`/`dismiss`/`snooze`/`expire`/`archive`) do not.

**Response `200`:** the updated suggestion object. **Errors:** `404
not_found` (unknown or owned by another user) · `409 invalid_transition`
(current status can't move there).

### `POST /api/suggestions/<id>/snooze`

**Request:** `{"until": "<ISO-8601 datetime, must be in the future>"}`

**Response `200`:** the updated suggestion, `status: "snoozed"`,
`snoozed_until` set. **Errors:** `400 bad_request` (missing/malformed/past
`until`) · `404 not_found` · `409 invalid_transition`.

### Suggestion object

| Field | Type | Notes |
|---|---|---|
| `id` | string | |
| `source` | string | The rule plugin's name, e.g. `calendar_schedule`, `gift_reminder`. |
| `title` | string | Plain, rule-generated. |
| `short_message` | string \| null | User-facing copy; AI-personalised when ranking succeeds. |
| `reason` | string \| null | Why it matters; filled only by AI ranking, `null` on the placeholder fallback. |
| `priority` | int | Rule-assigned; the placeholder-ranking fallback picks the highest. |
| `status` | string | `generated`\|`displayed`\|`viewed`\|`accepted`\|`dismissed`\|`snoozed`\|`completed`\|`expired`. |
| `snoozed_until` | string \| null | ISO datetime. |
| `metadata` | object | Source-specific payload (event/task/family-member ids, ...). |
| `archived` | bool | Independent of `status`. |
| `created_at` / `updated_at` | string | ISO datetime. |

### Rule plugins (August MVP)

`calendar_schedule` (back-to-back meetings) · `travel_time` (long
commute/heavy traffic) · `weather_context` (rain before commute) ·
`gift_reminder` (birthday in 7 days, from `FamilyMember.date_of_birth`) ·
`tasks_due` (overdue task) · `meet_upcoming` (video meeting starting soon) ·
`gmail_time_sensitive` (high-priority/action-required unread email).

Registered but permanently inert pending a future dependency:
`term_date` (needs US-E8-API-1's term-date extraction) and `public_holiday`
(no holiday data source exists in this codebase yet).

Registered as intentional no-op stubs proving the plugin interface
generalises to future sources: `chat_stub`, `groups_stub`, `news_stub`,
`keep_stub`, `travel_stub`.

---

## 26. Activity Log API (Epic E5)

A **product-facing** feed of approved writes and suggestion accept/complete
outcomes — "what did TALO do for me." Deliberately distinct from the
internal `AuditLog` (§11, `GET /api/audit/logs`), which records every
connector call (reads, previews, and executes alike, redacted JSON blobs)
for security/compliance purposes. The two logs coexist and are written
independently: an approved write is recorded to `AuditLog` (as always) *and*,
only for the specific actions below, to `ActivityLog` too.

**What is logged:** calendar event created/updated/deleted (Google and
Outlook), Google Meet/Outlook Teams meeting created, task created/updated/
completed/deleted (Google Tasks and Microsoft To Do), contact created/
updated/deleted (Google Contacts; Outlook Contacts is create-only), and
suggestion accepted/completed (§25) — the last two linked back to the
suggestion via `suggestion_id`.

**What is never logged:** any read-only query (Gmail search/count/unread/
deep-read, calendar/task/contact reads), Daily Brief generation, suggestion
generation, clarification questions, pending/rejected confirmations, and
ordinary chat messages/AI responses — none of these ever reach the write
choke point (`BaseConnector.execute_approved_action`) this log hooks into,
so exclusion is structural, not a per-call-site judgment call.

### `GET /api/activity`

Most recent activity entries for the signed-in user, newest first.

**Auth required:** Yes

**Query params:**

| Param | Default | Max |
|---|---|---|
| `limit` | `50` | `200` |

**Response:**

```json
{
  "activity": [
    {
      "id": "665f1234abcd",
      "activity_type": "calendar_event_created",
      "title": "Calendar event created",
      "description": "Client meeting",
      "suggestion_id": null,
      "source": "chat",
      "created_at": "2026-08-08T09:00:00+00:00"
    }
  ]
}
```

`activity_type` values: `calendar_event_created` / `calendar_event_updated` /
`calendar_event_deleted` · `task_created` / `task_updated` /
`task_completed` / `task_deleted` · `contact_created` / `contact_updated` /
`contact_deleted` · `suggestion_accepted` / `suggestion_completed`.

**Errors:** `401 unauthorized` (missing/invalid session).

---

## 27. Voice APIs (Epic E6)

Speech-to-text and text-to-speech behind a **pluggable provider**. The default
provider is a dependency-free local **stub**, so these endpoints are live and the
backend boots with **no** Google Speech credentials and **without** the Google
client libraries installed. The stub never contacts any third party; it returns
an obvious placeholder so it is clear no real speech processing occurred.

Switching to a real provider (Google today; Azure / OpenAI Audio / ElevenLabs in
future) is a configuration change plus a small adapter — the API contract below
does not change. See `docs/E6-voice-endpoints.md` for the provider architecture,
the full edge-case matrix, and the Google migration guide.

**Provider selection** is controlled by the `VOICE_PROVIDER` env var
(`stub` by default; `google` for the future Google provider). The Google
provider additionally requires `GOOGLE_SPEECH_CREDENTIALS` (a service-account
JSON path; falls back to `GOOGLE_APPLICATION_CREDENTIALS`) and the optional
`google-cloud-speech` / `google-cloud-texttospeech` packages.

**Common behaviour**

- **Auth required:** Yes (session cookie or `Authorization: Bearer <jwt>`).
- Every response carries an `X-Request-Id` header. Error bodies are
  `{"error", "message", "request_id"}`; success bodies are exactly as specified
  below (the request id is on the header only). Stack traces are never exposed.
- Missing credentials / unavailable provider → **503 `voice_unavailable`**,
  never 500.

---

### `POST /api/voice/transcribe`

Transcribes base64-encoded audio to text.

**Auth required:** Yes

**Request:**

```json
{
  "audio_base64": "AAECAwQ=",
  "encoding": "LINEAR16",
  "sample_rate_hz": 16000
}
```

- `audio_base64` (string, required) — base64-encoded audio bytes. Decoded size
  must be ≤ `VOICE_MAX_AUDIO_BYTES` (default 10 MB).
- `encoding` (string, required) — one of `LINEAR16`, `FLAC`, `MULAW`,
  `OGG_OPUS`, `AMR`, `AMR_WB`, `WEBM_OPUS`.
- `sample_rate_hz` (integer, required) — positive integer.

**Response:** `200`

```json
{ "text": "hello world" }
```

Silent or unrecognizable audio returns `200` with `{ "text": "" }` — **not** an
error. With the default stub provider, non-silent audio returns
`{ "text": "[stub transcription]" }`.

**Errors:**

| Status | `error` | When |
|---|---|---|
| 400 | `validation_error` | Missing/invalid body, non-JSON content type, malformed JSON, missing/invalid `audio_base64`, invalid base64, missing/unsupported `encoding`, missing/non-positive `sample_rate_hz`. |
| 401 | `unauthorized` | Missing, invalid, or expired session. |
| 413 | `payload_too_large` | Decoded audio exceeds `VOICE_MAX_AUDIO_BYTES`. |
| 502 | `voice_upstream_error` | The active provider failed. |
| 503 | `voice_unavailable` | Provider not configured/available (e.g. Google credentials or SDK missing), or circuit breaker open. |
| 504 | `voice_timeout` | The provider timed out. |

**Example error:**

```json
{
  "error": "voice_unavailable",
  "message": "Voice provider 'google' is not configured (set GOOGLE_SPEECH_CREDENTIALS to a service-account JSON path).",
  "request_id": "b1c2d3e4f5a6..."
}
```

---

### `POST /api/voice/synthesize`

Synthesizes speech audio from text.

**Auth required:** Yes

**Request:**

```json
{ "text": "hello" }
```

- `text` (string, required) — non-empty after trimming; length ≤
  `VOICE_MAX_TEXT_CHARS` (default 5000).

**Response:** `200`

```json
{
  "audio_base64": "U1RVQldBVgBoZWxsbw==",
  "mime_type": "audio/mpeg"
}
```

**Errors:**

| Status | `error` | When |
|---|---|---|
| 400 | `validation_error` | Missing/empty/whitespace `text`, non-string `text`, non-JSON body, or `text` longer than the limit. |
| 401 | `unauthorized` | Missing, invalid, or expired session. |
| 502 | `voice_upstream_error` | The active provider failed. |
| 503 | `voice_unavailable` | Provider not configured/available. |
| 504 | `voice_timeout` | The provider timed out. |

---

## Push notifications (Epic E7 — US-E7-API-1)

Device push-token registry plus the server-side send-eligibility engine (2/day
cap + 21:00–07:00 device-local quiet hours). Push delivery ships **disabled**
(`PUSH_ENABLED=false`, the default) until FCM/APNs credentials exist: the
registry endpoints below are fully live, but every send is a structured "push
disabled" no-op — a send is **never** faked. Every response carries an
`X-Request-Id` header; error bodies are `{ "error", "message", "request_id" }`
(the `401` from the shared session guard uses the standard auth envelope).

All queries are scoped to the signed-in user — a device token belonging to
another user is never read, mutated, or exposed, and the stored `push_token` is
never returned in any response.

### `POST /api/push/register`

Registers (or updates) the signed-in user's device push token. Idempotent by
`(user, push_token)`: a repeat call updates the existing row and revives one that
was previously unregistered — it never creates a duplicate.

**Auth required:** Yes

**Request:**

```json
{
  "push_token": "ExponentPushToken[abc123]",
  "platform": "ios",
  "timezone_offset_minutes": -300
}
```

- `push_token` (string, required) — the device push token (Expo/FCM/APNs). Never
  echoed back in any response.
- `platform` (string, required) — `ios` or `android`. Anything else → 400.
- `timezone_offset_minutes` (integer, required) — minutes to **add to UTC** for
  device-local time (east-positive), e.g. `0` = UTC, `60` = BST, `-300` =
  America/New_York (EST). Must be an integer in `-720..840`. Drives quiet hours
  and the per-device-day cap.

**Response:** `200`

```json
{
  "id": "6f1c…",
  "platform": "ios",
  "enabled": true,
  "timezone_offset_minutes": -300,
  "created_at": "2026-07-19T12:00:00+00:00",
  "updated_at": "2026-07-19T12:00:00+00:00"
}
```

**Errors:**

| Status | `error` | When |
|---|---|---|
| 400 | `invalid_platform` | `platform` is not `ios`/`android`. |
| 400 | `invalid_push_token` | `push_token` missing or empty. |
| 400 | `invalid_timezone` | `timezone_offset_minutes` missing, non-integer, or out of range. |
| 400 | `validation_error` | Body is not a JSON object / malformed JSON. |
| 401 | `unauthorized` | Missing, invalid, or expired session. |

**Example error:**

```json
{
  "error": "invalid_platform",
  "message": "'platform' must be one of ios, android.",
  "request_id": "b1c2d3e4f5a6…"
}
```

### `POST /api/push/unregister`

Soft-deletes the signed-in user's device push token (stamps `deleted_at`,
disables it). Idempotent and non-leaky: once the token is well-formed it always
returns `200`, whether or not a row actually matched — so it never reveals
another user's token.

**Auth required:** Yes

**Request:**

```json
{ "push_token": "ExponentPushToken[abc123]" }
```

- `push_token` (string, required) — the device push token to remove.

**Response:** `200`

```json
{ "unregistered": true }
```

**Errors:**

| Status | `error` | When |
|---|---|---|
| 400 | `validation_error` | `push_token` missing/empty, or body is not a JSON object. |
| 401 | `unauthorized` | Missing, invalid, or expired session. |

---

## Billing & day-7 paywall (Epic E7 — US-E7-API-2)

Stripe-backed subscription infrastructure plus a **day-7 paywall** behind two
feature flags. **Both flags default OFF** (`PAYWALL_NUDGE_ENABLED=false`,
`PAYWALL_HARD_BLOCK_ENABLED=false`), so `GET /api/billing/status` reports no gate
for any user until the product owner enables them — nothing is blocked
server-side; the API only surfaces booleans that the native app enforces.

Stripe delivery ships **disabled** (no credentials): `POST /api/billing/checkout`
returns a controlled `503 stripe_not_configured` and never fabricates a checkout
URL. Every response carries an `X-Request-Id` header; error bodies are
`{ "error", "message", "request_id" }`.

### `GET /api/billing/status`

Day-7 gating status for the signed-in user.

**Auth required:** Yes

**Response:** `200`

```json
{
  "day": 3,
  "nudge_due": false,
  "hard_blocked": false,
  "subscription_status": "none"
}
```

- `day` (integer) — whole days since signup (`User.created_at`).
- `nudge_due` (boolean) — `PAYWALL_NUDGE_ENABLED and day ≥ 7 and not subscribed`.
- `hard_blocked` (boolean) — `PAYWALL_HARD_BLOCK_ENABLED and day ≥ 7 and not subscribed`.
- `subscription_status` (string) — `none` / `trialing` / `active` / `canceled` / `past_due`.

An active/trialing subscription is never gated, regardless of day or flags.

### `POST /api/billing/checkout`

Creates a Stripe Checkout Session. No request body; the idempotency key travels
in a header. A replayed key returns the same session (Stripe-native idempotency)
— no duplicate session is created.

**Auth required:** Yes

**Request headers:**

- `Idempotency-Key` (required) — a client-generated key (e.g. a UUID).

**Response:** `200`

```json
{
  "checkout_url": "https://checkout.stripe.com/c/pay/cs_test_...",
  "session_id": "cs_test_..."
}
```

**Errors:**

| Status | `error` | When |
|---|---|---|
| 400 | `missing_idempotency_key` | `Idempotency-Key` header absent/blank. |
| 401 | `unauthorized` | Missing, invalid, or expired session. |
| 502 | `stripe_upstream_error` | Stripe reachable but the call failed. |
| 503 | `stripe_not_configured` | No Stripe credentials — never a fabricated URL. |

### `POST /api/billing/webhook`

Stripe → us. **Unauthenticated by design** — verified by the `Stripe-Signature`
header, not a session. **Idempotent**: a replayed event id is a `200` no-op
(Stripe delivers at-least-once; a `WebhookEvent` ledger row per event id
guarantees each event is applied once). Handles `checkout.session.completed`,
`customer.subscription.updated`, and `customer.subscription.deleted`.

**Request headers:**

- `Stripe-Signature` (required) — Stripe's signature header.

**Request body:** raw Stripe event JSON.

**Response:** `200`

```json
{ "received": true, "duplicate": false }
```

**Errors:**

| Status | `error` | When |
|---|---|---|
| 400 | `invalid_signature` | Bad or missing `Stripe-Signature`. |
| 503 | `stripe_not_configured` | No webhook secret configured. |

---

## School Term Dates (Epic E8 — US-E8-API-1)

Extract school term/holiday dates from a PDF/photo the parent uploaded in chat,
then save them to a child's family-member profile **only after the parent
confirms** (and optionally edits) them. The extraction step persists nothing — the
mandatory confirm step is the only writer, so an unconfirmed extraction is never
saved. Term dates are children's personal data (CAT 12); they live embedded on the
`family_members` document and are removed by the existing account-erasure flow.

All responses carry a `request_id` (and the `X-Request-Id` header); error bodies
are `{"error", "message", "request_id"}` (CAT 15). Ownership failures return `404`
(existence is never leaked).

### `POST /api/term-dates/extract`

Extract candidate term dates from a previously uploaded attachment. **Persists
nothing.**

**Auth required:** Yes

**Request:**

```json
{ "attachment_id": "665a…" }
```

> `attachment_id` is the id returned by `POST /api/chat/attachments`. Required,
> non-empty string.

**Response:** `200 OK`

```json
{
  "candidates": [
    { "label": "Autumn Term", "start_date": "2026-09-01", "end_date": "2026-10-23" }
  ],
  "children": [ { "id": "665b…", "name": "Jamie" } ],
  "ambiguous_child": false,
  "auto_assigned_family_member_id": "665b…"
}
```

- `candidates` — extracted ranges; **`[]`** when extraction fails, times out, or
  finds nothing usable (the client falls back to manual entry). Malformed ranges
  (missing/invalid dates, end before start, no label) are dropped, never guessed.
- With exactly one child, `ambiguous_child` is `false` and
  `auto_assigned_family_member_id` is that child's id; with zero or several
  children it is `true` and the id is `null` (the client asks which child).

**Errors:**

| Status | `error` | When |
|---|---|---|
| 400 | `validation_error` | Body is not a JSON object, or `attachment_id` is missing/empty. |
| 401 | `unauthorized` | No valid session. |
| 404 | `not_found` | `attachment_id` is unknown, malformed, or not the caller's. |

### `POST /api/term-dates/confirm`

Save the parent-confirmed term dates onto their child's family-member document.
This is the only endpoint that writes term dates.

**Auth required:** Yes

**Request:**

```json
{
  "family_member_id": "665b…",
  "term_dates": [
    { "label": "Autumn Term", "start_date": "2026-09-01", "end_date": "2026-10-23" }
  ]
}
```

> Each term date requires a non-empty `label` and ISO `YYYY-MM-DD` `start_date`
> and `end_date` with `end_date` on or after `start_date`. The confirmed list
> **replaces** the member's existing term dates (a repeated confirm is idempotent).

**Response:** `200 OK`

```json
{
  "family_member_id": "665b…",
  "term_dates": [
    { "label": "Autumn Term", "start_date": "2026-09-01", "end_date": "2026-10-23", "source": "chat_upload" }
  ]
}
```

**Errors:**

| Status | `error` | When |
|---|---|---|
| 400 | `validation_error` | Body not a JSON object; `family_member_id` missing/empty; `term_dates` not a non-empty list; any item has a missing label, non-ISO date, or `end_date` before `start_date` (with a `details` map). |
| 401 | `unauthorized` | No valid session. |
| 404 | `not_found` | `family_member_id` is unknown, deleted, or not the caller's — no write occurs. |
