# Google Automation Hub — Frontend API Guide

A complete reference for every REST endpoint, written for a frontend developer
connecting a React (or any JS/TS) app to this Flask backend.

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
    └── complete: true  →  Show preview panel
            payload: { title, start, end, timezone }
            mode: "write"  →  Show "Approve and Run" button
                │
                ▼
        POST /api/automation/approve  { tool, params: payload }
                │
                ▼
            result: { status: "created", event_id: "...", html_link: "..." }
```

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
  message?: string;       // shown to user when matched: false
  intent?: string;        // e.g. "create_calendar_event"
  action?: string;        // same as intent
  tool?: string;          // e.g. "calendar_create_event"
  function?: string;      // same as tool
  mode?: "read" | "write";
  collected?: Record<string, unknown>;  // fields collected so far
  connected?: boolean;    // is the required Google service connected?
  complete?: boolean;     // true = ready to approve/execute
  missing_fields?: string[];
  questions?: Question[];
  payload?: Record<string, unknown>;   // final params to pass to approve/execute
  state?: unknown;        // opaque — pass back unchanged on next turn
}
```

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

### Daily Brief — events-only MVP (US-E3-API-1)

| Method | Path | Auth | Query |
|--------|------|------|-------|
| GET | `/api/brief/daily` | Yes | `date` (optional, `YYYY-MM-DD`; default: today in the user's timezone) |

The home-screen feed. This first slice returns **today's events only**; `weather`,
`travel`, and `greeting` are present but `null`, and `suggestions` is `[]` — they
are filled by later stories (US-E3-API-2/-3, US-E4-API-2) as purely **additive**
fields, so the native home screen can build against the final envelope now.

Events are read through the same aggregator as `GET /api/calendar/events` and use
the identical shape (`{"id","title","start_time","end_time","location","provider"}`),
filtered to the target day and sorted by `start_time`. No connected calendar →
`events: []` with `200` (never an error). An external provider outage degrades
gracefully (that provider is skipped), so the brief never returns 5xx because a
third party is down.

**Request**

```bash
curl -H "Authorization: Bearer $TOKEN" http://localhost:5000/api/brief/daily
# optional explicit day:
curl -H "Authorization: Bearer $TOKEN" "http://localhost:5000/api/brief/daily?date=2026-07-11"
```

**Response** `200`

```json
{
  "date": "2026-07-11",
  "events": [
    {
      "id": "abc123",
      "title": "Standup",
      "start_time": "2026-07-11T09:00:00Z",
      "end_time": "2026-07-11T09:30:00Z",
      "location": "Zoom",
      "provider": "google"
    }
  ],
  "weather": null,
  "travel": null,
  "greeting": null,
  "suggestions": []
}
```

**Errors**

| Situation | HTTP | Body |
|-----------|------|------|
| No / invalid token | 401 | `{"error":"unauthorized","message":"Sign in required."}` |
| Malformed `date` (not `YYYY-MM-DD`) | 400 | `{"error":"bad_request","message":"'date' must be an ISO date (YYYY-MM-DD)."}` |
