# US-E3-API-1 · Brief service events-only MVP

> **Ticket:** [E3-01](../epics/E3-01-brief-service-events-only-mvp.md) · GitLab [#22](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/22)
> **Epic:** E3 — Daily Brief Home and Personalization · **Branch:** `feature/E3-daily-brief-home-and-personalization`
> **Completed:** 2026-07-11 · **Status:** ✅ Done

## The task / issue
A single "what's today look like" endpoint for the home screen: today's
events, sorted, for a given (or default-today) date — the foundation weather/
travel/greeting (later stories) enrich.

## What we found
No daily-brief concept existed yet; only the raw calendar-events API.

## How we solved it
- **`app/brief/brief_service.py::get_daily_brief`** — filters events to the
  target date, sorts by start time, and returns an envelope (`date`, `events`,
  plus placeholders for weather/travel/greeting/suggestions that later
  stories fill in). Degrades to `events: []` rather than erroring when no
  calendar is connected.
- **`app/api/brief.py`** — `GET /api/brief/daily`, `@login_required`, accepts
  an optional explicit date, defaults to today.

## Acceptance criteria — result
- [x] Returns today's events by default → `test_brief_api.py`
- [x] Accepts an explicit date → same file
- [x] Sorted by start time → same file
- [x] Malformed date → structured error, not a 500 → same file
- [x] All-day events handled → same file
- [x] No calendar connected → empty `events`, not an error → same file

## Tests
`backend/tests/test_brief_api.py` — auth, today-only filtering, empty state,
sort order, null placeholders, explicit date, malformed date, all-day events,
all passing.

## Notes / follow-ups
- US-E3-API-2 (weather/travel) and US-E3-API-3 (greeting) enrich this same
  envelope — see their solution docs.
