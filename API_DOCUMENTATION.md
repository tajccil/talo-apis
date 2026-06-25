# API Documentation

This document lists the REST APIs exposed by the Google Automation Hub backend
and how a frontend should call them.

## Base URL

Development defaults:

```text
Frontend: http://localhost:5173
Backend:  http://localhost:5000
```

From the Vite frontend, API requests can use relative paths like
`/api/auth/me` when the Vite proxy is configured. Otherwise use the backend
base URL directly, for example `http://localhost:5000/api/auth/me`.

## Frontend Fetch Setup

The app authenticates browser users with an httpOnly cookie. JavaScript should
not read or store tokens. Always send cookies with API calls:

```ts
async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  const res = await fetch(path, {
    ...options,
    credentials: "include",
    headers: {
      ...(options.body ? { "Content-Type": "application/json" } : {}),
      ...(options.headers || {}),
    },
  });

  const text = await res.text();
  const data = text ? JSON.parse(text) : {};

  if (!res.ok) {
    throw Object.assign(new Error(data.message || data.error || "Request failed"), {
      status: res.status,
      payload: data,
    });
  }

  return data as T;
}
```

For tests or non-browser clients, the backend also accepts:

```http
Authorization: Bearer <app-session-jwt>
```

## Common Error Responses

Most errors are JSON:

```json
{
  "error": "unauthorized",
  "message": "Sign in required."
}
```

Common statuses:

| Status | Meaning |
| --- | --- |
| `400` | Bad request or invalid/missing fields |
| `401` | User is not signed in |
| `403` | Missing Google scope or permission |
| `404` | Resource or service not found |
| `409` | Google service is not connected |
| `412` | Write action needs explicit approval |
| `502` | Upstream Google/API call failed |
| `503` | Backend feature or config is unavailable |

## Service Keys

Use these service keys in connection APIs:

| Service Key | What It Connects |
| --- | --- |
| `gmail` | Gmail read/search, draft, send |
| `contacts` | Google Contacts / People API |
| `calendar` | Google Calendar |
| `tasks` | Google Tasks |
| `meet` | Google Meet links through Calendar |
| `maps` | Google Maps, Places, Routes via server API key |
| `weather` | Google Weather via server API key |

`maps` and `weather` do not use per-user OAuth. They depend on server-side API
key configuration.

## Auth APIs

### `GET /api/health`

Checks backend status and important configuration.

Auth: No

Response:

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

### `GET /api/auth/login/google`

Starts Google sign-in. The frontend should call this, then redirect the browser
to `authorization_url`.

Auth: No

Response:

```json
{
  "authorization_url": "https://accounts.google.com/o/oauth2/v2/auth?..."
}
```

Frontend usage:

```ts
const data = await api<{ authorization_url: string }>("/api/auth/login/google");
window.location.href = data.authorization_url;
```

### `GET /api/google/oauth/callback`

Google redirects here after OAuth. The frontend should not call this manually.
On success, the backend sets the session cookie and redirects to the frontend.

Auth: Google OAuth redirect

Typical redirects:

```text
/dashboard?signed_in=1
/dashboard?connected=calendar
/?auth_error=token_exchange_failed
/dashboard?connect_error=session_mismatch
```

### `GET /api/auth/me`

Returns the signed-in user.

Auth: Yes

Response:

```json
{
  "user": {
    "id": "665f...",
    "email": "user@example.com",
    "display_name": "Test User",
    "avatar_url": "https://...",
    "created_at": "2026-06-25T10:30:00",
    "last_login_at": "2026-06-25T10:35:00"
  }
}
```

### `POST /api/auth/logout`

Clears the app session cookie.

Auth: No

Response:

```json
{
  "ok": true
}
```

## Connection APIs

### `GET /api/connections`

Lists connection status for every available service. Use this for dashboard
cards.

Auth: Yes

Response:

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
    }
  ]
}
```

### `GET /api/connections/{service}/capabilities`

Lists actions a service connector supports.

Auth: Yes

Path params:

| Name | Example |
| --- | --- |
| `service` | `calendar`, `gmail`, `maps` |

Response:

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
    }
  ]
}
```

### `POST /api/connections/{service}/connect`

Starts incremental OAuth for one Google service. For OAuth services, redirect
the browser to `authorization_url`.

Auth: Yes

Response for OAuth service:

```json
{
  "requires_oauth": true,
  "authorization_url": "https://accounts.google.com/o/oauth2/v2/auth?..."
}
```

Response for API-key service:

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

Frontend usage:

```ts
const data = await api<{ requires_oauth: boolean; authorization_url?: string }>(
  "/api/connections/calendar/connect",
  { method: "POST" }
);

if (data.requires_oauth && data.authorization_url) {
  window.location.href = data.authorization_url;
}
```

### `POST /api/connections/{service}/disconnect`

Disconnects one service by removing its scopes from the saved Google grant.
If it was the last connected service, the Google grant is revoked.

Auth: Yes

Response:

```json
{
  "service": "calendar",
  "disconnected": true
}
```

### `POST /api/connections/account/revoke`

Fully disconnects the Google account and deletes stored tokens.

Auth: Yes

Response:

```json
{
  "ok": true,
  "message": "Google account disconnected and tokens removed."
}
```

## Automation APIs

Important rule: write tools do not run immediately. Calendar create/update,
Gmail send, Tasks create, Contacts create, etc. always use preview then
explicit in-app approval.

### `GET /api/automation/tools`

Returns the full internal automation tool catalog.

Auth: Yes

Response:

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
        "properties": {}
      }
    }
  ]
}
```

### `POST /api/automation/interpret`

Takes a natural-language instruction and returns possible matching tools plus
clarification info. This is useful for an advanced/manual automation builder.

Auth: Yes

Request:

```json
{
  "instruction": "Create a calendar event tomorrow at 4 pm"
}
```

Response:

```json
{
  "matched": true,
  "suggestions": [
    {
      "tool": "calendar_create_event",
      "params": {},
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

### `POST /api/automation/collect`

Recommended API for the chat-like automation flow. It collects missing
requirements over multiple turns, then returns a final payload for approval.

Auth: Yes

Request for first message:

```json
{
  "message": "Create a calendar event called client meeting tomorrow at 4 pm for 1 hour",
  "state": null
}
```

Response when more information is needed:

```json
{
  "matched": true,
  "intent": "create_calendar_event",
  "tool": "calendar_create_event",
  "mode": "write",
  "collected": {
    "title": "Client meeting",
    "startDate": "2026-06-26",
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
      "suggestions": []
    }
  ],
  "state": {
    "intent": "create_calendar_event",
    "collected": {},
    "asked": ["endTime", "duration"]
  }
}
```

Response when complete:

```json
{
  "matched": true,
  "intent": "create_calendar_event",
  "tool": "calendar_create_event",
  "function": "calendar_create_event",
  "mode": "write",
  "connected": true,
  "complete": true,
  "missing_fields": [],
  "questions": [],
  "payload": {
    "title": "Client meeting",
    "start": "2026-06-26T16:00:00",
    "end": "2026-06-26T17:00:00",
    "timezone": "Asia/Kolkata"
  },
  "state": {
    "intent": "create_calendar_event",
    "collected": {},
    "asked": []
  }
}
```

If `matched` is `false`, show the returned `message` to the user.

### `POST /api/automation/execute`

Executes read tools immediately. For write tools, it only returns a preview and
does not perform the write.

Auth: Yes

Request for a read tool:

```json
{
  "tool": "maps_search_places",
  "params": {
    "query": "cafes near Bengaluru",
    "max_results": 5
  }
}
```

Response for a read tool:

```json
{
  "mode": "read",
  "tool": "maps_search_places",
  "result": {
    "query": "cafes near Bengaluru",
    "places": [],
    "count": 0
  }
}
```

Request for a write tool:

```json
{
  "tool": "calendar_create_event",
  "params": {
    "title": "Client meeting",
    "start": "2026-06-26T16:00:00",
    "end": "2026-06-26T17:00:00",
    "timezone": "Asia/Kolkata"
  }
}
```

Response for a write tool preview:

```json
{
  "mode": "write",
  "tool": "calendar_create_event",
  "requires_confirmation": true,
  "connector": "calendar",
  "action": "create_event",
  "preview": {
    "summary": "Create calendar event",
    "start": {
      "dateTime": "2026-06-26T16:00:00",
      "timeZone": "Asia/Kolkata"
    },
    "end": {
      "dateTime": "2026-06-26T17:00:00",
      "timeZone": "Asia/Kolkata"
    },
    "calendar_id": "primary"
  },
  "params": {}
}
```

### `POST /api/automation/approve`

Runs a write tool after the user explicitly clicks approve in the frontend.
Use this after `/api/automation/collect` returns `complete: true` for a write
tool, or after `/api/automation/execute` returns a write preview.

Auth: Yes

Request:

```json
{
  "tool": "calendar_create_event",
  "params": {
    "title": "Client meeting",
    "start": "2026-06-26T16:00:00",
    "end": "2026-06-26T17:00:00",
    "timezone": "Asia/Kolkata"
  }
}
```

Response:

```json
{
  "mode": "write",
  "tool": "calendar_create_event",
  "executed": true,
  "requires_confirmation": true,
  "result": {
    "status": "created",
    "event_id": "abc123",
    "html_link": "https://calendar.google.com/...",
    "hangout_link": null
  }
}
```

### Recommended Calendar Flow

1. Make sure the user is signed in: `GET /api/auth/me`.
2. Make sure Calendar is connected: `GET /api/connections`.
3. If Calendar is not connected: `POST /api/connections/calendar/connect`,
   then redirect to `authorization_url`.
4. Send the user message to `POST /api/automation/collect`.
5. If `complete: false`, ask the returned `questions` and call `collect` again
   with the returned `state`.
6. If `complete: true`, show the `payload` to the user.
7. When the user clicks approve, call `POST /api/automation/approve`.

## Workflow APIs

Workflows are saved automations. They are generic and store free-form
`trigger_config` and `action_config`.

### `GET /api/automation/workflows`

Lists saved workflows for the signed-in user.

Auth: Yes

Response:

```json
{
  "workflows": [
    {
      "id": "665f...",
      "name": "Morning digest",
      "natural_language_goal": "summarize unread",
      "enabled": false,
      "trigger_type": "manual",
      "trigger_config": {},
      "action_config": {},
      "created_at": "2026-06-25T10:00:00",
      "updated_at": "2026-06-25T10:00:00"
    }
  ]
}
```

### `POST /api/automation/workflows`

Creates a workflow.

Auth: Yes

Request:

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

Response: `201 Created`

```json
{
  "workflow": {
    "id": "665f...",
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
}
```

### `GET /api/automation/workflows/{workflow_id}`

Gets one workflow.

Auth: Yes

Response:

```json
{
  "workflow": {
    "id": "665f...",
    "name": "Morning digest",
    "natural_language_goal": "summarize unread emails",
    "enabled": false,
    "trigger_type": "manual",
    "trigger_config": {},
    "action_config": {}
  }
}
```

### `PATCH /api/automation/workflows/{workflow_id}`

Updates workflow fields.

Auth: Yes

Request:

```json
{
  "name": "Updated workflow name",
  "enabled": true,
  "action_config": {
    "tool": "calendar_create_event",
    "params": {
      "title": "Daily sync",
      "start": "2026-06-26T09:00:00",
      "end": "2026-06-26T09:30:00",
      "timezone": "Asia/Kolkata"
    },
    "auto_confirm": false
  }
}
```

Response:

```json
{
  "workflow": {
    "id": "665f...",
    "name": "Updated workflow name",
    "enabled": true,
    "action_config": {}
  }
}
```

### `DELETE /api/automation/workflows/{workflow_id}`

Deletes a workflow.

Auth: Yes

Response:

```json
{
  "ok": true
}
```

### `GET /api/automation/workflows/{workflow_id}/runs`

Lists run history for a workflow.

Auth: Yes

Response:

```json
{
  "runs": [
    {
      "id": "665f...",
      "workflow_id": "665f...",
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

### `POST /api/automation/workflows/{workflow_id}/run`

Runs a saved workflow's configured action.

Auth: Yes

Behavior:

- Read tools run immediately.
- Write tools pause for approval unless `action_config.auto_confirm` is `true`.

Response:

```json
{
  "run": {
    "id": "665f...",
    "status": "awaiting_approval",
    "output_summary": "Awaiting user approval for a write action."
  },
  "outcome": {
    "mode": "write",
    "tool": "calendar_create_event",
    "requires_confirmation": true,
    "preview": {}
  }
}
```

## Maps APIs

These are convenience APIs around the Maps connector. They require sign-in, but
they use the server-side `GOOGLE_MAPS_API_KEY`, not user OAuth scopes.

### `POST /api/maps/search`

Searches places by text.

Auth: Yes

Request:

```json
{
  "query": "cafes near Bengaluru",
  "max_results": 5
}
```

Response:

```json
{
  "query": "cafes near Bengaluru",
  "places": [
    {
      "place_id": "places/abc",
      "name": "Cafe",
      "address": "Main St",
      "location": {
        "latitude": 12.9716,
        "longitude": 77.5946
      },
      "rating": 4.5
    }
  ],
  "count": 1
}
```

### `POST /api/maps/directions`

Returns route distance, duration, encoded polyline, and a backend static map
path.

Auth: Yes

Request:

```json
{
  "origin": "Mumbai Airport",
  "destination": "Gateway of India",
  "travel_mode": "DRIVE"
}
```

Response:

```json
{
  "origin": "Mumbai Airport",
  "destination": "Gateway of India",
  "travel_mode": "DRIVE",
  "distance_meters": 25000,
  "distance_km": 25,
  "duration": "3600s",
  "encoded_polyline": "abcd...",
  "static_map_path": "/api/maps/static-map?polyline=abcd..."
}
```

### `POST /api/maps/distance-matrix`

Returns distance/duration cells between multiple origins and destinations.

Auth: Yes

Request:

```json
{
  "origins": ["Mumbai Airport", "Bandra"],
  "destinations": ["Gateway of India"],
  "travel_mode": "DRIVE"
}
```

Response:

```json
{
  "origins": ["Mumbai Airport", "Bandra"],
  "destinations": ["Gateway of India"],
  "cells": [
    {
      "origin_index": 0,
      "destination_index": 0,
      "origin": "Mumbai Airport",
      "destination": "Gateway of India",
      "distance_meters": 25000,
      "distance_km": 25,
      "duration": "3600s",
      "condition": "ROUTE_EXISTS"
    }
  ],
  "count": 1
}
```

### `GET /api/maps/static-map`

Proxies a Google Static Maps image while keeping the API key on the server.

Auth: Yes

Query params:

| Param | Required | Example | Notes |
| --- | --- | --- | --- |
| `polyline` | No | `abcd...` | Encoded route polyline |
| `center` | No | `Bengaluru` | Map center |
| `zoom` | No | `12` | Zoom level |
| `size` | No | `640x400` | Defaults to `640x400` |
| `scale` | No | `2` | Defaults to `2` |
| `markers` | No | `color:red|Bengaluru` | Can be repeated |

Response: image bytes, usually `image/png`.

Example:

```html
<img src="/api/maps/static-map?center=Bengaluru&zoom=12" alt="Map" />
```

## Audit APIs

### `GET /api/audit/logs`

Returns redacted audit log entries for the signed-in user.

Auth: Yes

Query params:

| Param | Required | Default | Max |
| --- | --- | --- | --- |
| `limit` | No | `50` | `200` |

Response:

```json
{
  "logs": [
    {
      "id": "665f...",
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

## Tool Names For Automation

Common tool names used with `/api/automation/execute` and
`/api/automation/approve`:

| Tool | Mode | What It Does |
| --- | --- | --- |
| `calendar_list_calendars` | read | List calendars |
| `calendar_list_events` | read | List calendar events |
| `calendar_find_free_time` | read | Free/busy lookup |
| `calendar_create_event` | write | Create calendar event |
| `calendar_update_event` | write | Update calendar event |
| `calendar_cancel_event` | write | Delete/cancel calendar event |
| `gmail_search_messages` | read | Search Gmail |
| `gmail_list_unread` | read | List unread email |
| `gmail_read_message` | read | Read one email |
| `gmail_create_draft` | write | Create draft |
| `gmail_send_message` | write | Send email |
| `tasks_list_task_lists` | read | List task lists |
| `tasks_list_tasks` | read | List tasks |
| `tasks_create_task` | write | Create task |
| `tasks_complete_task` | write | Complete task |
| `tasks_update_task` | write | Update task |
| `tasks_delete_task` | write | Delete task |
| `contacts_list_contacts` | read | List contacts |
| `contacts_search_contacts` | read | Search contacts |
| `contacts_create_contact` | write | Create contact |
| `contacts_update_contact` | write | Update contact |
| `contacts_delete_contact` | write | Delete contact |
| `meet_create_meeting` | write | Create Calendar event with Meet link |
| `maps_search_places` | read | Search places |
| `maps_place_details` | read | Get place details |
| `maps_get_directions` | read | Get directions |
| `maps_distance_matrix` | read | Get distance matrix |
| `weather_current` | read | Current weather |
| `weather_forecast` | read | Daily forecast |

The frontend can also call `GET /api/automation/tools` to discover this list at
runtime instead of hard-coding it.
