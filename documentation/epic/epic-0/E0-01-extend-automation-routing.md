# US-E0-API-1 · Extend automation routing for weather, maps & calendar

> **Epic:** [E0 — Chat Assistant Core](README.md) · **Priority** P0 · **Status** ✅ Done (2026-07-07)
> **Ticket spec:** [`../../../docs/epics/E0-01-extend-automation-routing-for-weather-maps-calendar.md`](../../../docs/epics/E0-01-extend-automation-routing-for-weather-maps-calendar.md)
> **Solution log:** [`../../../docs/solutions/E0-01-extend-automation-routing.md`](../../../docs/solutions/E0-01-extend-automation-routing.md)
> **Auth / base URL / how to run:** see [epic README](README.md#how-to-connect-this-api-shared-by-all-tickets)

---

## 1. What we built

The chat assistant already understood **Gmail, Calendar, Tasks, Contacts, and Meet**. This ticket extended the same single chat surface so it also understands **weather** and **maps/places/directions** — "one assistant for all domains" — while keeping the rule that *write* actions never run without explicit approval.

Concretely, four new tools became reachable through the existing automation pipeline:

| Tool name | Mode | What it does | Parameters |
|-----------|------|--------------|------------|
| `weather_current` | read | Current weather for a place | `location` (required) |
| `weather_forecast` | read | Multi-day forecast for a place | `location` (required) |
| `maps_search_places` | read | Find places ("cafes near me") | `query` (required) |
| `maps_get_directions` | read | Directions / distance between two points | `origin`, `destination` (required) |

All four are **read** tools, so they execute immediately (no approval step). The write-approval gate is unchanged and still covered here as a regression guard.

**No new endpoints were added.** The feature rides the existing automation routes:

| Method & path | Role in the flow |
|---------------|------------------|
| `POST /api/automation/interpret` | One-shot: instruction → ranked tool **suggestions** (+ extracted params, + clarification). |
| `POST /api/automation/collect` | Multi-turn: fills required fields by asking follow-up questions, then returns a ready-to-run **payload**. |
| `POST /api/automation/execute` | Runs a tool. **Read** → runs now. **Write** → returns a preview to approve. |
| `POST /api/automation/approve` | Executes a previously-previewed **write** action after the user confirms. |
| `GET  /api/automation/tools` | Lists the whole tool catalog with each tool's `mode`/`input_schema`. |

How a message flows through the system:

```
user text ──► /interpret  (or /collect for back-and-forth)
                  │  picks tool + extracts params (rules; LLM refines if GEMINI_API_KEY set)
                  ▼
          read tool?  ──► /execute ──► result (runs immediately)
          write tool? ──► /execute ──► preview ──► /approve ──► result
```

---

## 2. How to pass the parameters

All four endpoints take a **JSON body** (`Content-Type: application/json`).

### `POST /api/automation/interpret`

| Field | Type | Required | Notes |
|-------|------|----------|-------|
| `instruction` | string | ✅ | The user's natural-language message, e.g. `"what's the weather in Bengaluru?"`. |

### `POST /api/automation/collect`

| Field | Type | Required | Notes |
|-------|------|----------|-------|
| `message` | string | ✅ | The user's latest message. Empty/blank → `400 bad_request`. |
| `state` | object \| null | — | The `state` object returned by the **previous** `/collect` turn. Pass `null` (or omit) to start fresh. This is how multi-turn slot-filling remembers what was already collected. |
| `conversation_id` | string | — | Optional. Scopes conversation history/context so references like "the PDF I uploaded earlier" resolve. |

### `POST /api/automation/execute`

| Field | Type | Required | Notes |
|-------|------|----------|-------|
| `tool` | string | ✅ | A tool name, e.g. `weather_current`. Missing → `400 bad_request`. |
| `params` | object | — | The tool's parameters (see table in §1). For weather: `{"location": "Bengaluru"}`. |
| `confirmed` | boolean | — | Default `false`. Only meaningful for **write** tools; read tools ignore it. |
| `state` | object | — | Optional prior chat state; used to enrich calendar follow-ups. |

### `POST /api/automation/approve`

| Field | Type | Required | Notes |
|-------|------|----------|-------|
| `tool` | string | ✅ | The write tool to run (e.g. `calendar_create_event`). |
| `params` | object | ✅ | The exact params from the preview you're approving. |

> **Tool parameter reference** — weather: `location`; `maps_search_places`: `query`; `maps_get_directions`: `origin` + `destination`. You usually don't hand-build these: `/interpret` and `/collect` extract them from the user's text for you and hand back a `params`/`payload` object you can pass straight to `/execute`.

---

## 3. How to send requests

Set `$TOKEN` first (see [epic README](README.md#getting-a-token)).

### A) Ask "what tool is this?" — interpret

```bash
curl -s -X POST http://localhost:5000/api/automation/interpret \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"instruction": "what'\''s the weather in Bengaluru?"}'
```

### B) Places near me — interpret then execute

```bash
# 1) interpret → suggestion is maps_search_places with params.query
curl -s -X POST http://localhost:5000/api/automation/interpret \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"instruction": "restaurants near me"}'

# 2) execute the read tool immediately
curl -s -X POST http://localhost:5000/api/automation/execute \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"tool": "maps_search_places", "params": {"query": "restaurants near me"}}'
```

### C) Multi-turn weather — collect (asks for the location when it's missing)

```bash
# Turn 1: no place given → the assistant asks which location
curl -s -X POST http://localhost:5000/api/automation/collect \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"message": "what'\''s the weather?", "state": null}'

# Turn 2: answer the question, echoing back the `state` from turn 1
curl -s -X POST http://localhost:5000/api/automation/collect \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"message": "Bengaluru", "state": { ...state object from turn 1... }}'
```

### D) A write action — execute (preview) then approve

```bash
# execute a write tool → you get a PREVIEW, nothing is created yet
curl -s -X POST http://localhost:5000/api/automation/execute \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"tool": "calendar_create_event",
       "params": {"title": "Sync", "start": "2026-06-24T09:00:00Z", "end": "2026-06-24T09:30:00Z"}}'

# approve → the event is actually created
curl -s -X POST http://localhost:5000/api/automation/approve \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"tool": "calendar_create_event",
       "params": {"title": "Sync", "start": "2026-06-24T09:00:00Z", "end": "2026-06-24T09:30:00Z"}}'
```

### JavaScript (browser, cookie session)

```js
const res = await fetch("http://localhost:5000/api/automation/interpret", {
  method: "POST",
  credentials: "include",                 // send the session cookie
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ instruction: "what's the weather in Bengaluru?" }),
});
const data = await res.json();
```

---

## 4. How to see the response (output)

### `/interpret` — ranked suggestions

```json
{
  "instruction": "what's the weather in Bengaluru?",
  "matched": true,
  "suggestions": [
    {
      "tool": "weather_current",
      "matched_keywords": ["weather"],
      "params": { "location": "Bengaluru" },
      "mode": "read",
      "requires_confirmation": false,
      "connected": true,
      "clarification": { "complete": true, "missing_fields": [] }
    }
  ]
}
```

- `suggestions[]` is ranked best-first (up to 3). Take `suggestions[0]`.
- `mode` = `read` → safe to call `/execute` straight away. `mode` = `write` → expect a preview/approve step.
- `connected` tells you whether the user has linked the service that tool needs (`false` → prompt them to connect).
- `clarification.complete: false` means required params are still missing — switch to `/collect` to gather them.
- If `GEMINI_API_KEY` is configured, the top suggestion may carry `"source": "ai"` and a `"reason"`; the shape is otherwise identical.

### `/collect` — still gathering (missing location)

```json
{
  "matched": true,
  "intent": "weather_current",
  "tool": "weather_current",
  "mode": "read",
  "collected": {},
  "connector": "weather",
  "connected": true,
  "complete": false,
  "missing_fields": ["location"],
  "questions": [{ "field": "location", "question": "Which city or place should I check?" }],
  "ask": "Which city or place should I check?",
  "state": { "intent": "weather_current", "collected": {}, "asked": ["location"] }
}
```

Show `ask` to the user, then send their reply back in the next `/collect` call **together with `state`**.

### `/collect` — complete (ready to run)

```json
{
  "matched": true,
  "intent": "weather_current",
  "tool": "weather_current",
  "mode": "read",
  "collected": { "location": "Bengaluru" },
  "complete": true,
  "missing_fields": [],
  "questions": [],
  "payload": { "location": "Bengaluru" },
  "state": { "intent": "weather_current", "collected": { "location": "Bengaluru" }, "asked": [] }
}
```

When `complete: true`, pass `tool` + `payload` to `/execute`.

### `/execute` — read tool result

```json
{
  "mode": "read",
  "tool": "maps_search_places",
  "result": { "count": 1, "places": [ { "id": "p1", "name": "Cafe", "address": "St" } ] }
}
```

### `/execute` — write tool (preview only, NOT executed)

```json
{
  "mode": "write",
  "tool": "calendar_create_event",
  "requires_confirmation": true,
  "preview": { "title": "Sync", "start": "2026-06-24T09:00:00Z", "end": "2026-06-24T09:30:00Z" }
}
```

Note the absence of `"executed": true` — nothing was written. Show the `preview`, get a yes, then call `/approve`.

### `/approve` — write executed

```json
{
  "mode": "write",
  "tool": "calendar_create_event",
  "executed": true,
  "requires_confirmation": true,
  "result": { "event_id": "evt9", "htmlLink": "http://…" }
}
```

### Error / edge responses

| Situation | HTTP | Body |
|-----------|------|------|
| No / invalid token | 401 | `{"error":"unauthorized","message":"Sign in required."}` |
| `/collect` with blank `message` | 400 | `{"error":"bad_request","message":"'message' is required."}` |
| `/execute` or `/approve` without `tool` | 400 | `{"error":"bad_request","message":"'tool' is required."}` |
| Service not configured (no `GOOGLE_MAPS_API_KEY`) | 200 | `/collect` returns `matched:false`, `reply:"unavailable"` and a friendly `message` — **not** an error dump. |
| Automation disabled (`GOOGLE_AUTOMATION_ENABLED=false`) | 503 | Flask error page / JSON `Automation is disabled`. |
| Google upstream failure on a write | 502 | `{"error":"upstream_service_error","message":"…"}` |

---

## 5. How to connect this API

1. **Base URL:** `http://localhost:5000` (dev) — see [epic README → run](README.md#how-to-run-the-backend).
2. **Authenticate:** obtain a session (cookie or Bearer JWT) — see [epic README → How to connect](README.md#how-to-connect-this-api-shared-by-all-tickets). Every call needs it.
3. **Wire the chat loop:**
   - Simple one-shot: `POST /interpret` → take `suggestions[0]` → if `mode:"read"` and no missing fields, `POST /execute`.
   - Conversational: `POST /collect` each turn, echoing back the previous `state`, until `complete:true`, then `POST /execute` with `tool` + `payload`.
   - Writes: after `/execute` returns a `preview`, confirm with the user, then `POST /approve` with the same `tool` + `params`.
4. **Handle `connected:false`** by prompting the user to link the relevant Google service before executing.
5. **Rate limit:** default `60 per minute` per client — back off on HTTP 429.

### Acceptance criteria — verified

- ✅ Weather query → formatted answer (`test_interpret_suggests_weather_tool`, weather connector shapes the result).
- ✅ "near me" places query → maps results (`test_interpret_suggests_maps_tool`, `test_execute_read_tool`).
- ✅ Write intent + approval → executes (`test_execute_write_returns_preview_then_approve`).
- ✅ Ambiguous/unsupported → clarifying question, not an error dump (`test_collect_weather_asks_for_location_if_missing`).
- ✅ Write intent + no approval → no mutation (preview-then-approve; `execution_policy.py` gate).

Full suite: **388 passed** (`cd backend && venv/bin/python -m pytest -p no:warnings`), as of 2026-07-11. The weather/maps routing this ticket introduced was later extended (US location work) with "here"/"near me" resolution, reverse-geocode ("where am I"), and multi-stop traffic-aware directions — all riding the same `/interpret → collect → execute` pipeline, with the acceptance tests above still green.

---

## 6. Frontend integration — how a frontend calls maps/weather (2026-07-16)

**The frontend never sees `GOOGLE_MAPS_API_KEY` — it lives only in `backend/.env`
and is read server-side (`app/config.py`), never sent in any API response.** The
browser/native client always talks to the backend's own routes; the backend adds
the key itself when it calls Google. This is the same pattern the static-map
proxy uses (`GET /api/maps/static-map` — see `docs/epics` §Maps — builds the
Google Static Maps URL server-side and streams back the image, so the key never
appears in an `<img src>` either).

This repo's own web app (`frontend/src/pages/AutomationChat.tsx`) drives weather
and maps purely through the chat pipeline from §1–§3 above — there's no
maps-specific fetch call. The one function that runs every read tool (weather,
maps, calendar, everything) looks like this:

```ts
// frontend/src/pages/AutomationChat.tsx — after /collect returns complete:true
const path = isWrite ? "/api/automation/approve" : "/api/automation/execute";
const outcome = await api.post<{ result?: unknown; summary?: string }>(path, {
  tool: data.tool,       // e.g. "weather_current" or "maps_get_directions"
  intent: data.intent,
  params: data.payload,  // e.g. {"location": "Bengaluru"}
  state: data.state,
});
// Prefer the backend's own plain-English `summary` so the UI never has to
// know the shape of a weather vs. directions result:
const readText = summaryFrom(outcome.result) || mapsHeadlineFrom(outcome.result) || "Here's what I found.";
```

`api.post` (`frontend/src/api/client.ts`) is a thin `fetch` wrapper that always
sends `credentials: "include"` — the httpOnly session cookie authenticates the
call; no token or key is ever held in JavaScript.

**For a different/external frontend** (not this repo's React app) that wants
maps/weather without building the full chat loop, two options:

1. **Direct maps REST endpoints** (simpler, maps-only, still no key exposed):
   `POST /api/maps/search`, `POST /api/maps/directions`, `POST /api/maps/distance-matrix`,
   `GET /api/maps/static-map` — same auth (cookie or `Authorization: Bearer`), plain
   JSON in/out, documented in `frontend/src/lib/apiCatalog.ts` ("Maps" group).
   There is **no equivalent direct REST endpoint for weather** — weather is only
   reachable through `/api/automation/execute` with `tool: "weather_current"` or
   `"weather_forecast"` (§2–§3 above), since it was built as a chat tool, not a
   standalone feature.
2. **The automation pipeline** (§1–§4 above) for both maps and weather uniformly —
   `interpret`/`collect` → `execute` — the same one path that also covers
   calendar/mail/tasks, so a client that already implements the chat loop for
   those gets maps/weather for free by calling `/execute` with the right `tool`.

**Operational note:** whichever path is used, all of it depends on one shared
`GOOGLE_MAPS_API_KEY` (`app/config.py:91`) — `maps_connector.py` (search/directions/
distance-matrix/geocode/reverse-geocode/static-map) **and** `weather_connector.py`
(current/forecast) both read this single key; there's no separate weather key.
If a request 502s with an upstream error, check two things in Google Cloud
Console before assuming a code bug: (a) the relevant API (Maps/Places/Routes/
Geocoding/**Weather**) is enabled for the project, and (b) that API is included
in the key's own "API restrictions" allow-list — a key can work for some of
these APIs and be blocked on others simultaneously (this happened live on
2026-07-16: Geocoding was fixed by rotating the key, but Weather stayed blocked
because the new key's restrictions list didn't include it either — see
`docs/solutions/E0-01-extend-automation-routing.md`'s 2026-07-16 update).
