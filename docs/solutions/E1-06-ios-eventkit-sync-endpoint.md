# US-E1-API-6 · iOS EventKit sync endpoint

> **Ticket:** [E1-06](../epics/E1-06-ios-eventkit-sync-endpoint.md) · GitLab [#18](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/18)
> **Epic:** E1 — Auth and Calendar Foundation · **Branch:** `feature/E1-auth-and-calendar-foundation`
> **Completed:** 2026-07-09 · **Status:** ✅ Done

## The task / issue
iOS has no server-side OAuth calendar of its own — the native app reads
on-device EventKit and needs to push a snapshot up so those events appear
alongside Google/Microsoft ones in the unified events API.

## What we found
No endpoint or model existed for device-pushed calendar data.

## How we solved it
- **`app/models/ios_synced_event.py::IosSyncedEvent`** — one row per synced
  event; storage is a **full-replace snapshot per sync** (not an incremental
  diff): each sync soft-deletes the user's prior rows (`deleted_at`) and
  inserts the new batch, so a device that's since deleted an event doesn't
  leave a stale row behind.
- **`POST /api/calendar/ios-sync`** — accepts the snapshot, validates the
  payload shape, and performs the soft-delete-then-insert.
- Wired into `calendar_aggregator.py` so iOS events appear in
  `GET /api/calendar/events` alongside Google/Microsoft.

## Acceptance criteria — result
- [x] Requires auth → covered in `test_ios_sync_api.py`
- [x] Stores the snapshot → same file
- [x] A second sync fully replaces (not duplicates) the prior batch → same file
- [x] Malformed payload rejected with a structured error → same file
- [x] Appears in the unified events API → `test_events_endpoint_includes_ios_events`

## Tests
`backend/tests/test_ios_sync_api.py` — auth, storage, full-replace-not-dupe,
and malformed-payload rejection, all passing.

## Notes / follow-ups
- None outstanding for this story.
