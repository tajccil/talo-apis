# US-E1-API-5 · Calendar aggregator & unified events API

> **Epic:** [E1 — Auth & Calendar Foundation](README.md) · **Priority** P0 · **Status** ✅ Implemented
> **Ticket spec:** [`../../../docs/epics/E1-05-calendar-aggregator-and-unified-events-api.md`](../../../docs/epics/E1-05-calendar-aggregator-and-unified-events-api.md)
> **Auth / base URL:** see [epic README](README.md#how-to-run--authenticate-shared-by-all-e1-tickets)

---

## 1. What we built

The **single events feed** the Daily Brief (E3) and the native week view build on. It merges events from every source the user has connected — Google, Outlook (Microsoft), and iOS device events — into one **deduped, time-sorted** list with a canonical shape.

| Method & path | Auth | Purpose |
|---------------|------|---------|
| `GET /api/calendar/events` | Yes | Merged/deduped/sorted events across all providers. |

New code: `backend/app/calendar/calendar_aggregator.py` and the route in `backend/app/api/calendar.py`.

**Canonical event shape** (used everywhere downstream — don't invent a second one):
```json
{ "id": "…", "title": "…", "start_time": "ISO8601", "end_time": "ISO8601", "location": "… | null", "provider": "google | microsoft | ios" }
```

Design highlights:
- **Generic:** `merge_events(sources)` takes a list of source-fetcher callables — new providers are just another fetcher, nothing is hardcoded to "Google only".
- **Resilient:** each source is wrapped in try/except — if one provider fails (e.g. a Graph timeout) the others **still return**, never a total failure.
- **Dedupe:** by `(start_time, title.lower())`, keeping the higher-priority provider (`google > microsoft > ios`).
- **Sort:** ascending by `start_time`.

---

## 2. How to pass the parameters

### `GET /api/calendar/events`
| Param | In | Required | Notes |
|-------|----|----------|-------|
| `start` | query | — | ISO 8601 window start. Defaults to *now* if omitted. |
| `end` | query | — | ISO 8601 window end. Defaults to *start + 7 days* if omitted. |

Which sources are queried is derived automatically from the user's connections: Google Calendar (if the OAuth scope is connected), each connected Microsoft account, and the user's iOS-synced events.

---

## 3. How to send requests

```bash
# Explicit window
curl -s -H "Authorization: Bearer $TOKEN" \
  "http://localhost:5000/api/calendar/events?start=2026-07-11T00:00:00Z&end=2026-07-18T00:00:00Z"

# Default 7-day window
curl -s -H "Authorization: Bearer $TOKEN" http://localhost:5000/api/calendar/events
```

```js
const params = new URLSearchParams({ start, end }); // both optional
const res = await fetch(`http://localhost:5000/api/calendar/events?${params}`, {
  credentials: "include",           // or Authorization: Bearer
});
const { events, count } = await res.json();
```

---

## 4. How to see the response (output)

```json
// GET /api/calendar/events → 200
{
  "events": [
    { "id": "g1", "title": "Standup",   "start_time": "2026-07-11T09:00:00Z", "end_time": "2026-07-11T09:15:00Z", "location": null,   "provider": "google" },
    { "id": "m8", "title": "1:1",       "start_time": "2026-07-11T11:00:00Z", "end_time": "2026-07-11T11:30:00Z", "location": "Teams", "provider": "microsoft" },
    { "id": "i3", "title": "School run","start_time": "2026-07-11T15:00:00Z", "end_time": "2026-07-11T15:30:00Z", "location": "Home",  "provider": "ios" }
  ],
  "count": 3
}
```

- Events are sorted by `start_time`; duplicates across providers collapse to one.
- **No calendars connected → `{"events": [], "count": 0}`** (not an error).
- If a provider errors mid-request, its events are simply absent — the response still `200`s with the rest.

| Situation | HTTP |
|-----------|------|
| Not signed in | 401 `unauthorized` |
| Success (incl. empty) | 200 |

---

## 5. How to connect this API

1. Ensure the user has **signed in** and connected ≥ 1 calendar (Google/Outlook) and/or has pushed iOS events ([E1-06](E1-06-ios-eventkit-sync.md)).
2. `GET /api/calendar/events` with an optional `start`/`end` window → render `events` directly; they're pre-sorted and deduped.
3. Branch UI on `provider` for per-source styling/icons.
4. **This is the contract** the brief and week-view consume — treat the shape as stable.

### Acceptance criteria — verified (`tests/test_calendar_aggregator.py`, 7 tests)
- ✅ merges multiple providers · ✅ dedupes same time+title (keeps higher-priority provider)
- ✅ sorted by `start_time` · ✅ continues when one provider fails · ✅ empty when nothing connected
- ✅ endpoint includes iOS events end-to-end · ✅ requires auth
