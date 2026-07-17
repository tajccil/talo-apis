# US-E3-API-2 · Brief weather and travel integration

> **Ticket:** [E3-02](../epics/E3-02-brief-weather-and-travel-integration.md) · GitLab [#23](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/23)
> **Epic:** E3 — Daily Brief Home and Personalization · **Branch:** `feature/E3-daily-brief-home-and-personalization`
> **Completed:** 2026-07-17 · **Status:** ✅ Done

## The task / issue
Fill in the `weather` and `travel` fields the brief envelope already reserved as
`null` (from #22), without changing the envelope shape, and **cache** them
per-user/day so a second brief load doesn't re-pay the Weather + Routes round trip
(NFR: brief `<800ms` P95). Every failure must degrade to `null`, never a 500.

## What we found
- `brief_service.py::_enrich` already populated `weather` (`_current_weather`) and
  `travel` (`_next_travel`) with graceful `try/except → None`, reusing the existing
  `WeatherConnector` and `travel_planner` — that half had been pulled forward
  during E3-01. **What was missing was the caching layer** (an explicit acceptance
  criterion + DoD item) and the dedicated test coverage.
- No cache infrastructure existed for the brief.

## How we solved it
- **`app/models/brief_cache.py`** — new `BriefCache` document keyed by
  `(user_id, kind, cache_key)` with `payload` + `expires_at`. A **TTL index** GCs
  old rows, but freshness is enforced in code (`cache_get` ignores expired rows)
  so it's correct even under mongomock (no TTL expiry) and before the index sweeps.
  `cache_get`/`cache_set` are best-effort — any DB error is a cache MISS, never an
  exception. Registered in `models/__init__.py`.
- **`app/brief/brief_service.py`** — `_current_weather` / `_next_travel` now
  check the cache first, call the connector on a miss, and **write-through only on
  success** (errors are never cached, so a transient failure doesn't poison it).
  Keys: weather `f"{date}:{coords}"`, travel `f"{date}:{destination}:{arrive_by}"`.
  TTL threaded from the API (`get_daily_brief(..., cache_ttl_seconds=...)`), kept
  Flask-free with a sane default for direct callers.
- **`app/config.py`** — `BRIEF_CACHE_TTL_SECONDS` (default 900s = 15 min: balances
  the latency win against weather going stale over a day). `api/brief.py` passes it.

## Acceptance criteria — result
- [x] weather snapshot when location available → `test_brief_includes_weather_when_location_available`
- [x] travel duration for next located event → `test_brief_travel_shown_for_next_location_event`
- [x] API fail → brief still loads (200) → `test_brief_weather_null_on_upstream_timeout`
- [x] no `GOOGLE_MAPS_API_KEY` → `weather` null, 200 → `test_brief_weather_null_when_maps_not_configured`
- [x] next event has no `location` → `travel` null, planner never called → `test_brief_travel_null_when_no_location_events`
- [x] 10s timeout / circuit breaker → field degrades to null (connectors already enforce the timeout; caught here)
- [x] second call same day → served from cache → `test_brief_weather_cached_on_second_call` (+ `_refetched_when_cache_expired` proves staleness handling)

## Tests
`backend/tests/test_brief_weather_travel.py` (7 tests) + the existing
`test_brief_enriches_today_with_weather_and_travel`. Full suite: **899 passed**.

```
../venv/bin/python -m pytest tests/test_brief_weather_travel.py -q   # 7 passed
```

## Notes / follow-ups
- Weather location currently comes from the user's live device location
  (`location_service.coords_str_for`); the profile-postcode fallback waits on
  US-E2-API-2 (profiles now exist — a future tweak can prefer postcode).
- TTL is 15 min, not a strict whole-day, so weather stays reasonably fresh; the
  "twice in a day → cached" criterion holds for loads within the window.
