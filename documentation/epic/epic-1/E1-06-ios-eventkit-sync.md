# US-E1-API-6 · iOS EventKit sync endpoint

> **Epic:** [E1 — Auth & Calendar Foundation](README.md) · **Priority** P0 · **Status** ✅ Implemented
> **Ticket spec:** [`../../../docs/epics/E1-06-ios-eventkit-sync-endpoint.md`](../../../docs/epics/E1-06-ios-eventkit-sync-endpoint.md)
> **Auth / base URL:** see [epic README](README.md#how-to-run--authenticate-shared-by-all-e1-tickets)

---

## 1. What we built

iOS has no server-side OAuth calendar, so the native app reads on-device **EventKit** and pushes a snapshot up. This endpoint stores that snapshot so the aggregator ([E1-05](E1-05-calendar-aggregator.md)) can include Apple Calendar events alongside Google/Outlook.

| Method & path | Auth | Purpose |
|---------------|------|---------|
| `POST /api/calendar/ios-sync` | Yes | Store the posted EventKit batch (full-replace). |

New code: `backend/app/models/ios_synced_event.py` (`IosSyncedEvent`, soft-deleted) and the route in `backend/app/api/calendar.py`.

**Full-replace semantics:** each sync soft-deletes the user's previous live batch and inserts the new one, so re-syncing the same device **never duplicates** rows (simplicity over incremental diffing, per the ticket). An **empty** batch clears the user's device events. All events are validated **before any write** (no partial writes).

---

## 2. How to pass the parameters

### `POST /api/calendar/ios-sync` — JSON body
| Field | Type | Required | Notes |
|-------|------|----------|-------|
| `events` | array | ✅ | The full current EventKit snapshot. May be empty (clears all). Must be a list. |
| `events[].title` | string | ✅ | Non-empty. |
| `events[].start_time` | string | ✅ | ISO 8601. |
| `events[].end_time` | string | ✅ | ISO 8601. |
| `events[].location` | string | — | Optional. |

If any event is missing a required field, the **whole** request is rejected (`400`) and nothing is written.

---

## 3. How to send requests

```bash
curl -s -X POST http://localhost:5000/api/calendar/ios-sync \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"events":[
        {"title":"School run","start_time":"2026-07-11T08:00:00Z","end_time":"2026-07-11T08:30:00Z","location":"Home"},
        {"title":"Dentist","start_time":"2026-07-11T14:00:00Z","end_time":"2026-07-11T14:45:00Z"}
      ]}'
```

```js
// Native app, typically on app foreground after reading EventKit
await fetch("http://localhost:5000/api/calendar/ios-sync", {
  method: "POST",
  headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
  body: JSON.stringify({ events }),   // the FULL current device snapshot
});
```

Then `GET /api/calendar/events` includes these with `"provider":"ios"`.

---

## 4. How to see the response (output)

```json
// POST /api/calendar/ios-sync → 200
{ "synced": 2, "provider": "ios" }
```

| Situation | HTTP | `error` |
|-----------|------|---------|
| Not signed in | 401 | `unauthorized` |
| `events` not a list | 400 | `invalid_payload` |
| An event missing title/start/end | 400 | `invalid_event` (no rows written) |
| Success (incl. empty batch) | 200 | — |

---

## 5. How to connect this API

1. On the device, read EventKit for the window you care about.
2. POST the **entire current snapshot** as `events` — do not send diffs. The server replaces the previous batch atomically.
3. Call it on a natural trigger (app foreground) — there's no server-initiated sync.
4. To clear device events (e.g. permission revoked), POST `{"events": []}`.
5. Synced events surface via [`GET /api/calendar/events`](E1-05-calendar-aggregator.md) with `provider:"ios"`.

### Acceptance criteria — verified (`tests/test_ios_sync_api.py`, 6 tests)
- ✅ requires auth · ✅ stores events · ✅ re-sync replaces the batch (no duplicates)
- ✅ malformed payload → 400 with no partial write · ✅ non-list `events` → 400 · ✅ empty batch clears events
