# Frontend Integration Guide — Google Automation Hub API

This is everything a frontend developer needs to talk to the backend. You never
need the backend source code — you only configure **one** environment variable
and point your requests at it.

---

## 1. The one variable you set

Put the backend's public base URL in your frontend `.env`:

```env
# Vite
VITE_API_URL=https://api.mydomain.com
```

```env
# Non-Vite bundlers (CRA/Next/etc.) — use whatever your tool exposes to the client
API_BASE_URL=https://api.mydomain.com
```

- The value is the **origin only** — no trailing slash, no `/api`.
- **Every** endpoint lives under `/api`, so you call `` `${VITE_API_URL}/api/...` ``.
- Switching between dev / staging / prod is **only** a change to this value. No
  backend change is ever required.

| Environment | `VITE_API_URL` |
|---|---|
| Local dev (direct)   | `http://localhost:5000` |
| Local dev (via Vite proxy) | leave calls relative (`/api/...`) — see §6 |
| Staging              | `https://staging-api.mydomain.com` |
| Production           | `https://api.mydomain.com` |

---

## 2. The one rule: send credentials

Auth is a secure **httpOnly cookie** (`gah_session`) that the backend sets after
Google sign-in. Your JavaScript never reads or stores it — the browser attaches
it automatically **only if you opt in** on every request:

- `fetch`: `credentials: "include"`
- `axios`: `withCredentials: true`
- `XMLHttpRequest`: `xhr.withCredentials = true`

If you forget this, protected endpoints return **401 Unauthorized**.

> For the cookie to be accepted cross-origin, the backend must (a) list your exact
> origin in its CORS allow-list and (b) use HTTPS in production. That's the backend
> team's job — coordinate your deployed origin with them (see §7).

---

## 3. Minimal API client

```ts
// api.ts
const BASE = import.meta.env.VITE_API_URL ?? ""; // "" => same-origin (dev proxy)

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    method,
    credentials: "include",                                   // <-- REQUIRED
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error((data as any).message || res.statusText), { status: res.status, payload: data });
  return data as T;
}

export const api = {
  get:  <T>(p: string) => request<T>("GET", p),
  post: <T>(p: string, b?: unknown) => request<T>("POST", p, b),
  patch:<T>(p: string, b?: unknown) => request<T>("PATCH", p, b),
  del:  <T>(p: string) => request<T>("DELETE", p),
};
```

axios equivalent:

```ts
import axios from "axios";
export const http = axios.create({
  baseURL: import.meta.env.VITE_API_URL,
  withCredentials: true,        // <-- REQUIRED
});
```

---

## 4. Sign-in flow (Google OAuth)

The backend runs the whole OAuth dance; the frontend just kicks it off and reads
the result.

```ts
// 1. Ask the backend for the Google consent URL, then send the browser there.
async function signIn() {
  const { authorization_url } = await api.get<{ authorization_url: string }>("/api/auth/login/google");
  window.location.href = authorization_url;         // full-page redirect to Google
}

// 2. Google -> backend callback -> backend sets the session cookie and
//    redirects the browser to FRONTEND_URL/dashboard?signed_in=1
//    (the backend team points FRONTEND_URL at your app).

// 3. On app load, check who's signed in:
async function currentUser() {
  try { return (await api.get<{ user: unknown }>("/api/auth/me")).user; }
  catch (e: any) { if (e.status === 401) return null; throw e; }
}

// 4. Sign out:
const signOut = () => api.post("/api/auth/logout");
```

There is **nothing to handle at the callback URL yourself** — it points at the
backend, not your app. Your app only needs a route to land on afterwards (e.g.
`/dashboard`) that calls `/api/auth/me`.

---

## 5. Example requests

```ts
// Health (public — great for a connectivity check, no cookie needed)
await api.get("/api/health");
// -> { status: "ok", automation_enabled: true, ... }

// Who am I (protected)
await api.get("/api/auth/me");
// -> { user: { id, email, display_name, avatar_url, ... } }

// List connected Google services (protected)
await api.get("/api/connections");
// -> { connections: [ { service, connected, ... }, ... ] }

// Natural-language automation (protected)
await api.post("/api/automation/interpret", { instruction: "email John the report tomorrow 9am" });

// List audit log (protected)
await api.get("/api/audit/logs?limit=20");
```

Plain `fetch`, no client library:

```js
const API = import.meta.env.VITE_API_URL;
const res = await fetch(`${API}/api/auth/me`, { credentials: "include" });
console.log(res.status, await res.json());
```

`curl` (verifies the deployed backend independent of any frontend):

```bash
API=https://api.mydomain.com
curl -i "$API/api/health"                        # 200, public
curl -i "$API/api/auth/me"                        # 401 without a session (expected)
```

---

## 6. Local development

**Option 1 — talk to the backend directly (simplest).**

```env
VITE_API_URL=http://localhost:5000
```

Ask the backend team to include your dev origin in the allow-list, e.g.
`GOOGLE_ALLOWED_ORIGINS=http://localhost:5173`.

**Option 2 — Vite dev proxy (no CORS at all; matches the reference app).**
Leave `VITE_API_URL` empty and make **relative** calls (`/api/...`); Vite proxies
them to the backend so the browser sees one origin:

```ts
// vite.config.ts
export default defineConfig({
  server: { proxy: { "/api": { target: "http://localhost:5000", changeOrigin: true } } },
});
```

---

## 7. What to tell the backend team

So your requests are accepted, give them your app's **exact deployed origin(s)**:

- Production: e.g. `https://app.mydomain.com`
- Preview/staging: e.g. `https://staging.mydomain.com`
- Local dev: e.g. `http://localhost:5173`

They add these to `GOOGLE_ALLOWED_ORIGINS` and set `FRONTEND_URL` to your app.
**Recommended:** host your app on a subdomain of the backend's domain
(`app.mydomain.com` + `api.mydomain.com`) — then the session cookie works in every
browser with no third-party-cookie caveats.

---

## 8. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| 401 on every protected call | cookie not sent | add `credentials:"include"` / `withCredentials:true` |
| CORS error in console | origin not allow-listed | send backend team your exact origin (scheme+host+port) |
| Logged in, but `/me` is 401 in Safari/Firefox | third-party cookie blocked (frontend on a different domain than API) | host frontend on a subdomain of the API domain, or use token auth |
| Cookie set but never sent | `SameSite=None` without HTTPS | backend must serve HTTPS + `SESSION_COOKIE_SECURE=true` |
| Works locally, fails in prod | `VITE_API_URL` still points at localhost | set the prod value at build time |
