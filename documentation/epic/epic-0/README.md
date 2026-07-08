# Epic E0 — Chat Assistant Core

> **Priority** P0 · **Status** ✅ Done (both tickets complete) · Branch `feature/E0-chat-assistant-core`
> Internal spec: [`../../../docs/epics/E0-00-epic-chat-assistant-core.md`](../../../docs/epics/E0-00-epic-chat-assistant-core.md)

## Why this epic exists

TALO's pitch is **one chat assistant across every domain** — calendar, Gmail, tasks, contacts, Meet, **weather, and maps/places** — instead of siloed feature screens. Epic E0 is the API backbone of that pitch. It has two stories:

| Ticket | Title | What it delivers | Doc |
|--------|-------|------------------|-----|
| **US-E0-API-1** | Extend automation routing for weather / maps / calendar | The chat surface (`/api/automation/interpret → collect → execute → approve`) now also answers **weather** and **places/maps** questions, with the write-approval gate intact. | [E0-01-extend-automation-routing.md](E0-01-extend-automation-routing.md) |
| **US-E0-API-2** | Chat attachments endpoint for term-date uploads | `POST /api/chat/attachments` stores an uploaded PDF/photo and marks it `queued` for later extraction (Epic E8). Plus conversation-history endpoints. | [E0-02-chat-attachments-endpoint.md](E0-02-chat-attachments-endpoint.md) |

## Status

- ✅ Both stories implemented and committed on `feature/E0-chat-assistant-core` (`bf4ecdf`, `ac4ffcc`, `100b066`).
- ✅ Full backend test suite green (90+ passing).
- ✅ `API_DOCUMENTATION.md` updated for the new/changed contracts.

---

## How to run the backend

The dev backend runs in Docker and listens on port **5000**.

```bash
# From the repo root
docker compose up -d          # backend :5000, frontend :8080, MongoDB :27017
# Rebuild after code changes:
docker compose up -d --build backend
```

Base URL used throughout these docs: **`http://localhost:5000`**
(In production the API sits behind Caddy over HTTPS; only the host changes — paths and payloads are identical.)

Two runtime flags matter for E0:

| Config | Default | Effect |
|--------|---------|--------|
| `GOOGLE_AUTOMATION_ENABLED` | `true` | When `false`, every `/api/automation/*` route returns **503**. |
| `GOOGLE_MAPS_API_KEY` | _empty_ | Required for weather **and** maps to return live data. Without it the chat replies with a friendly "not set up yet" message instead of erroring. |
| `GEMINI_API_KEY` | _empty_ | Optional. When set, an LLM improves tool selection and question phrasing. Everything works rule-based without it. |
| `AUTOMATION_RATE_LIMIT` | `60 per minute` | Per-client rate limit on the automation routes. |

---

## How to connect this API (shared by all tickets)

**Every** E0 endpoint is protected by `@login_required`. Authentication is a signed **app session JWT**, accepted two ways:

1. **httpOnly cookie** — set automatically after the browser Google sign-in flow. Browser clients send it automatically (use `credentials: "include"` in `fetch`).
2. **`Authorization: Bearer <jwt>` header** — for non-browser clients (mobile apps, scripts, tests).

Both carry the same JWT; pick whichever suits your client.

### Getting a token

| Client | How |
|--------|-----|
| **Browser** | Redirect the user to `GET /api/auth/login/google`, let them complete Google OAuth. The callback sets the session cookie. Subsequent requests just need `credentials: "include"`. |
| **Mobile / native** | `POST /api/auth/google/mobile` with a Google `id_token` → response contains a Bearer JWT to store and send on every request. |
| **Confirm you're signed in** | `GET /api/auth/me` → `{"user": {…}}` if the session is valid, `401` otherwise. |

### The auth header

```
Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...
```

If the token is missing or invalid, **any** endpoint returns:

```json
HTTP/1.1 401 Unauthorized
{ "error": "unauthorized", "message": "Sign in required." }
```

### One-liner to set `$TOKEN` for the examples

The ticket docs assume a shell variable `$TOKEN` holds a valid JWT:

```bash
export TOKEN="<paste a valid session JWT here>"
# then, in every example:
curl -H "Authorization: Bearer $TOKEN" ...
```

### Common error shape

All E0 endpoints return errors as:

```json
{ "error": "<machine_slug>", "message": "<human-readable explanation>" }
```

paired with an HTTP status (`400`, `401`, `404`, `413`, `503`, `502`). Slugs are stable — branch your client on `error`, show `message` to the user.
