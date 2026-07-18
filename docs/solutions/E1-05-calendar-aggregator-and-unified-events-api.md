# US-E1-API-5 · Calendar aggregator and unified events API

> **Ticket:** [E1-05](../epics/E1-05-calendar-aggregator-and-unified-events-api.md) · GitLab [#17](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/17)
> **Epic:** E1 — Auth and Calendar Foundation · **Branch:** `feature/E1-auth-and-calendar-foundation`
> **Completed:** 2026-07-09 · **Status:** ✅ Done

## The task / issue
One endpoint that merges events from every connected calendar (Google,
Microsoft, iOS) into a single, deduplicated, sorted list — so the frontend
never has to know how many providers a user has connected.

## What we found
Google and Microsoft calendars could each be read individually, but nothing
merged them into one unified view.

## How we solved it
- **`app/calendar/calendar_aggregator.py`** — fetches from every connected
  provider in parallel, normalizes each into a common event shape, de-dupes,
  and sorts by start time. A single provider failing (e.g. an expired
  Microsoft token) degrades to the events the other providers returned rather
  than failing the whole request.
- **`GET /api/calendar/events`** — the unified read route.

## Acceptance criteria — result
- [x] Merges events across connected providers → `test_calendar_aggregator.py`
- [x] Dedupes and sorts by start time → same file
- [x] One provider failing doesn't fail the whole response → same file
- [x] Empty state (no providers connected) → same file

## Tests
`backend/tests/test_calendar_aggregator.py` — merge, dedupe, sort,
partial-provider-failure resilience, and empty-state, all passing.

## Notes / follow-ups
- iOS-synced events (US-E1-API-6) plug into this same aggregator once that
  story lands — see `test_events_endpoint_includes_ios_events`.
