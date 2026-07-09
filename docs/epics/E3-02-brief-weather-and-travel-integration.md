# US-E3-API-2 · Brief weather and travel integration

> **Epic:** [E3 — Daily Brief Home and Personalization](E3-00-epic-daily-brief-home-and-personalization.md) · Priority **P0** · Due **2026-08-01**  
> **Milestone:** Phase 2 — W4 Weather + Travel · GitLab [#23](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/23)  
> **Branch:** `feature/E3-daily-brief-home-and-personalization`  
> **Status:** ⬜ Todo

#### User story
**AS A** user
**I WANT** weather and travel in brief
**SO THAT** I can plan my day

#### Acceptance criteria
- Given location when brief loads then weather snapshot included
- Given next location event when travel computable then duration shown
- Given API fail then brief still loads
- Given no weather API key configured (`GOOGLE_MAPS_API_KEY` unset) then `weather` is `null` and the request still returns 200 (not a 500)
- Given the user's next event has no `location` field then `travel` is `null` — no travel duration is fabricated
- Given weather/route calls exceed 10s then the circuit breaker times out and the field degrades to `null` rather than blocking the whole brief response (NFR: outbound HTTP 10s timeout with circuit breakers)
- Given the same user requests the brief twice in one day then weather/route lookups are served from a per-user/day cache, not re-fetched (NFR: brief API <800ms P95 requires caching)

#### Context
Second slice of Epic E3's brief API. `US-E3-API-1` (talo-apis#22, already shipped) established the response envelope with `weather` and `travel` as stable `null` placeholders — this story fills them in without changing the envelope shape. Consumed by native's `US-E3-NAT-2` (talo-native#22, weather/travel UI on home). This is also where the NFR "Daily Brief API: <800ms P95 (cached weather/routes per user/day)" starts to matter — events-only was cheap, but a live Weather API call plus a Routes API call per request will blow the budget without caching.

#### Current codebase state
- `backend/app/brief/brief_service.py::get_daily_brief(user, date=None)` exists (from #22) and currently sets `weather` / `travel` to `None` unconditionally — this story fills in the real values.
- Reusable connectors already exist and do not need to be built:
  - `backend/app/integrations/google/weather_connector.py::WeatherConnector` — `read_current(params)` where `params = {"location": "<city or 'lat,lng'>"}`. No per-user OAuth needed; it reuses the server-side `GOOGLE_MAPS_API_KEY` (see `_api_key()`), so it works for any authenticated user regardless of connected accounts. Returns `{"location", "temperature_c", "feels_like_c", "humidity_percent", "condition", "wind_kph", "wind_direction", "precipitation_chance_percent", "uv_index"}`.
  - `backend/app/integrations/google/maps_connector.py::MapsConnector` — `read_get_directions(params)` where `params = {"origin", "destination", "travel_mode"}` (default `DRIVE`). Returns `{"origin", "destination", "distance_meters", "distance_km", "duration", "encoded_polyline", "static_map_path", ...}`. Call via `.execute_read_action("get_directions", params)` — see `backend/app/api/maps.py` for the existing calling convention (`MapsConnector(g.current_user).execute_read_action(...)`).
  - Both connectors raise `MapsNotConfiguredError` (from `app/integrations/core/permission_policy.py`) if `GOOGLE_MAPS_API_KEY` is missing, and `requests.exceptions.RequestException`/`HTTPError` on network failure — both must be caught in the brief service and converted to `null` fields, never allowed to bubble into a 500.
- **Blocked on `US-E2-API-2`** (locale/postcode on profile) for the fallback location when no GPS override is sent. If the `profiles` collection / country_code+postcode fields aren't merged yet, stub the location resolution behind `# TODO(US-E2-API-2): read postcode from profile` and use a hardcoded/env-configurable default location so the weather/travel code path is still testable — do not fake weather data itself.
- No caching layer exists yet in this codebase (no Redis, no Flask-Caching). Options: MongoEngine document as a simple per-user/day cache table (`WeatherCache`/`RouteCache` with `user_id`, `cache_key`, `payload`, `expires_at`, TTL index), or in-process cache like `token_manager.py`'s `_access_cache` pattern (module-level dict + lock) if a single-process pilot deployment makes that acceptable — call out the tradeoff in code comments if you pick the in-process option (won't survive a restart or work with >1 worker).

#### Scope
- In scope: populating `weather` and `travel` on the existing envelope; graceful degradation on any external API failure or missing config; per-user/day caching to hit the <800ms P95 target.
- Out of scope: GPS override handling (native sends postcode/city today; `US-E3-NAT-3` / profile GPS fields add device-location override later — accept a plain `location` string for now), suggestion engine (`US-E4-API-2`), forecast (multi-day) — only `read_current` is needed for the brief, not `read_forecast`.
- Travel is computed only for the **next event that has a non-empty `location` field** — do not attempt travel for all-day events or events without a location.

#### Technical approach
- Modify `backend/app/brief/brief_service.py::get_daily_brief`:
  - After fetching `events`, resolve a `location` string for weather: profile postcode (once US-E2-API-2 lands) else a configured fallback.
  - Call `WeatherConnector(user).execute_read_action("current", {"location": location})`, wrap in `try/except` catching `MapsNotConfiguredError` and `requests.RequestException` → log and set `weather = None`.
  - Find the first upcoming event with a `location` field; if found, call `MapsConnector(user).execute_read_action("get_directions", {"origin": location, "destination": event["location"]})`, same try/except pattern → `travel = None` on any failure. On success, shape `travel` as `{"destination_event_id": ..., "duration": route["duration"], "distance_km": route["distance_km"]}`.
  - Add caching: e.g. `backend/app/models/brief_cache.py::BriefCache` (MongoEngine `Document`, `meta={"indexes": [{"fields": ["expires_at"], "expireAfterSeconds": 0}]}`, fields `user_id`, `kind` (`"weather"`/`"travel"`), `cache_key`, `payload`, `created_at`, `expires_at`) — check cache before calling the connector, write through after a successful call, keyed by `(user_id, kind, date, location/destination)`.
- No change to the `GET /api/brief/daily` route signature in `backend/app/api/brief.py`.
- Response envelope additions (building on #22's contract, now non-null):
  ```json
  {
    "date": "2026-08-01",
    "events": [ ... ],
    "weather": {
      "location": "SW1A 1AA", "temperature_c": 18.2, "feels_like_c": 17.5,
      "condition": "Cloudy", "precipitation_chance_percent": 20
    },
    "travel": {
      "destination_event_id": "evt_123", "duration": "1800s", "distance_km": 12.4
    },
    "greeting": null,
    "suggestions": []
  }
  ```
  `weather`/`travel` remain `null` (not omitted) when unavailable — native's `US-E3-NAT-2` already codes against "shown or hidden on failure" based on a null check.

#### Test plan
New file `backend/tests/test_brief_weather_travel.py`, pytest + mongomock, mocking `WeatherConnector`/`MapsConnector` (e.g. `unittest.mock.patch`) rather than hitting real Google APIs:
- `test_brief_includes_weather_when_location_available` — mock `WeatherConnector.execute_read_action` to return a fixed payload, assert it appears verbatim under `weather`.
- `test_brief_weather_null_when_maps_not_configured` — mock connector to raise `MapsNotConfiguredError`, assert `weather` is `null` and the response is still 200.
- `test_brief_weather_null_on_upstream_timeout` — mock connector to raise `requests.exceptions.Timeout`, assert `weather` is `null`, 200 response, no unhandled exception.
- `test_brief_travel_shown_for_next_location_event` — seed events where the next one has a `location`, mock `MapsConnector`, assert `travel.duration` matches.
- `test_brief_travel_null_when_no_location_events` — seed events with no `location` field, assert `travel` is `null` and `MapsConnector` is never called.
- `test_brief_weather_cached_on_second_call` — call the service twice in the same day, assert the connector mock is only invoked once (cache hit on the second call).

#### Manual verification
```bash
### Requires GOOGLE_MAPS_API_KEY configured for real weather/travel data
curl -H "Authorization: Bearer $TOKEN" http://localhost:5000/api/brief/daily
### Expect 200, weather populated with today's conditions, travel populated if next event has a location

### Simulate missing key
GOOGLE_MAPS_API_KEY= curl -H "Authorization: Bearer $TOKEN" http://localhost:5000/api/brief/daily
### Expect 200, weather: null, travel: null — never a 500
```

#### Definition of done
- [ ] All acceptance criteria above pass (automated tests green)
- [ ] `API_DOCUMENTATION.md`'s `GET /api/brief/daily` entry (added by #22) updated to document the populated `weather`/`travel` shapes and the "null on failure" contract
- [ ] Brief response time measured with caching in place; document the P95 in the MR description against the <800ms NFR target
- [ ] No P0/P1 bugs open
- [ ] MR targets `stage`, branch `feature/23-brief-weather-travel`

#### Dependencies
- Blocked by: `US-E2-API-2` (locale/postcode on profile — needed for weather location fallback; stub with a TODO if not merged), Google credentials (`GOOGLE_MAPS_API_KEY` covering Maps Platform Weather + Routes + Places APIs)
- Blocks: `US-E3-NAT-2` (native weather/travel UI consumes these exact fields)

#### Details
| Field | Value |
|-------|-------|
| Epic | E3 — Daily Brief Home and Personalization |
| Repo | talo-apis |
| Week | W4 |
| Deadline | 2026-08-01 |
| Phase 2 features | 3,12 |
| Dependencies | US-E2-API-2; Google credentials |
| Deliverables | brief_service weather maps integration |

#### Development workflow (CAT 10)
- Branch: `feature/<issue-iid>-<short-slug>` (use GitLab issue IID after creation)
- MR target: `stage` (requires approver review per CortexCraft CI/CD standard)
- Definition of done: all acceptance criteria pass; no P0/P1 bugs

#### Standards applicable
- [ ] CAT 15 (API)

---
_Assigned by **tajccil** per Phase 2 plan. Source: `talo/epics-and-stories.csv`._

---

## Definition of Done (local workflow)

- [ ] Implementation complete
- [ ] All acceptance criteria above verified
- [ ] Tests written and passing (all test cases green)
- [ ] Committed on branch `feature/E3-daily-brief-home-and-personalization` and pushed to GitLab
- [ ] Ticket [#23](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/23) status updated

