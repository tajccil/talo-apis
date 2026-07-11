# US-E3-API-1 · Brief service — events-only MVP

> **Epic:** [E3 — Daily Brief Home & Personalization](README.md) · **Priority** P0 · **Due** 2026-07-11 · **Status** ✅ Done (2026-07-11)
> **Ticket spec:** `docs/epics/E3-01-brief-service-events-only-mvp.md` · GitLab [#22](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/22)
> **Auth / base URL / how to run:** see [epic README](README.md)

---

## 1. What we built

The **Daily Brief** home-screen feed — the payoff for connecting a calendar during onboarding. This first slice is **events-only**: it returns today's events and nothing else yet.

The important design decision is the **stable response envelope**. `weather`, `travel`, and `greeting` are already in the response as `null`, and `suggestions` is `[]`. Later stories fill them in as **purely additive** fields, so the native home screen builds against the final shape *now* and never handles a breaking contract change mid-epic.

One new endpoint:

| Method & path | Auth | Role |
|---------------|------|------|
| `GET /api/brief/daily` | ✅ | Today's brief for the signed-in user (events only). |

It is a **thin wrapper** over the calendar aggregator (`US-E1-API-5`) — it reuses that exact event shape, filters to the target day, and sorts by start time. There is deliberately **no second event schema**. New files: `backend/app/brief/brief_service.py` (logic, no Flask/HTTP so it's unit-testable) and `backend/app/api/brief.py` (the blueprint). No new database model — the brief reads through the aggregator, it persists nothing.

**Graceful by design:** no connected calendar → `events: []` with `200` (not an error); a provider outage skips that provider and still returns the rest — the brief never 5xxs because a third party is down.

---

## 2. How to pass the parameters

`GET /api/brief/daily` takes no body. One optional query parameter:

| Param | In | Required | Notes |
|-------|----|----------|-------|
| `date` | query | — | `YYYY-MM-DD`. Defaults to **today in the user's timezone** (server `DEFAULT_TIMEZONE` until profiles land in US-E2-API-2). A malformed value → `400 bad_request`. |

The user is always taken from the session (`g.current_user`) — never from the request.

---

## 3. How to send requests

```bash
# today's brief
curl -H "Authorization: Bearer $TOKEN" http://localhost:5000/api/brief/daily

# a specific day
curl -H "Authorization: Bearer $TOKEN" "http://localhost:5000/api/brief/daily?date=2026-07-11"

# no token → 401
curl -i http://localhost:5000/api/brief/daily
```

```js
// Browser (cookie session) — the whole home-screen fetch is one call:
const res = await fetch("/api/brief/daily", { credentials: "include" });
const brief = await res.json();
```

---

## 4. How to see the response (output)

### `200` — success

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

- `events[]` — today only, sorted by `start_time`, in the canonical shape shared with `GET /api/calendar/events` (`id`, `title`, `start_time`, `end_time`, `location`, `provider`). `provider` is one of `google` / `microsoft` / `ios`.
- `weather` / `travel` / `greeting` — always present, `null` until US-E3-API-2 / US-E3-API-3. **Render around them, don't assume they stay null.**
- `suggestions` — `[]` until US-E4-API-2.
- No connected calendar (or none with events today) → `events: []`, still `200`.

### Errors

| Situation | HTTP | Body |
|-----------|------|------|
| No / invalid token | 401 | `{"error":"unauthorized","message":"Sign in required."}` |
| Malformed `date` | 400 | `{"error":"bad_request","message":"'date' must be an ISO date (YYYY-MM-DD)."}` |

---

## 5. How to connect this API (frontend)

1. **Base URL & auth:** same session as everything else — the browser sends the httpOnly cookie (`credentials: "include"`); native sends `Authorization: Bearer <token>`.
2. **The home screen is one request.** On mount, `GET /api/brief/daily`. Render `date` as the header, map `events[]` into the timeline.
3. **Code defensively for the additive fields.** Treat `weather`, `travel`, `greeting` as "may be null now, may be populated later" and `suggestions` as a list that may fill up — that is the whole point of the fixed envelope. Ship the events UI now; the same screen lights up automatically when US-E3-API-2/-3 land, with no contract change.
4. **Empty state, not error state.** `events: []` with `200` means "connect a calendar" — link the user to the connections dashboard, don't show an error.
5. **Timezone:** "today" is resolved server-side in the user's timezone, so the client shouldn't re-filter by its own clock. Pass `?date=` only when the user explicitly navigates to another day.

Reference `useDailyBrief` hook (native `US-E3-NAT-1`):

```ts
export function useDailyBrief(date?: string) {
  const qs = date ? `?date=${date}` : "";
  return useQuery(["brief", date], async () => {
    const res = await api.get<DailyBrief>(`/api/brief/daily${qs}`);
    return res; // { date, events[], weather, travel, greeting, suggestions }
  });
}
```

### Acceptance criteria — verified (`tests/test_brief_api.py`, 15 tests)

- ✅ `test_daily_brief_requires_auth` (401) · ✅ `test_daily_brief_returns_today_events_only`
- ✅ `test_daily_brief_empty_when_no_calendar_connected` (200 + `[]`) · ✅ `test_daily_brief_events_sorted_by_start_time`
- ✅ `test_daily_brief_response_envelope_has_null_placeholders` (locks the contract)
- ✅ Edge cases: explicit `date`, malformed `date` → 400, all-day events, unparseable start skipped, one-day window passed to the aggregator, service is context-free.

**Verified live (2026-07-11):** `401` unauth; `200` with `events: []` + all null placeholders for a fresh account; `?date=not-a-date` → `400`; explicit `date` echoed back. Full backend suite: **403 passed**.
