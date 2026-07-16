# US-E0-API-1 · Extend automation routing for weather, maps & calendar

> **Ticket:** [E0-01](../epics/E0-01-extend-automation-routing-for-weather-maps-calendar.md) · GitLab [#11](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/11)
> **Epic:** E0 — Chat Assistant Core · **Branch:** `feature/E0-chat-assistant-core`
> **Completed:** 2026-07-07 · **Status:** ✅ Done

## The task / issue
Make the single chat surface (`/api/automation/interpret` → `/collect` → `/execute`)
answer **weather** and **places/maps** questions in addition to the existing
Gmail/Calendar/Tasks/Contacts/Meet domains — "one assistant for all domains" —
while keeping the write-approval gate intact.

## What we found
Two things, before any code:

1. **The repo layout.** `/home/rizwan/mcp` *is* the talo-apis repo (same GitLab
   remote); the nested `talo-apis/` folder is a redundant second clone on `main`.
   All real work lives in `/home/rizwan/mcp`.
2. **A broken branch.** The tip commit `fd82789 "stash changes"` had committed an
   unresolved `git stash pop` — merge-conflict markers in 5 files
   (`collect_service.py`, `auth/routes.py`, `integrations/google/auth.py`,
   `api/connections.py`, `tests/test_oauth.py`). The code wouldn't even import.
   The parent commit `f994cb2` was clean and **already contained the full E0-01
   feature** (weather/maps routing, schemas, connectors, and passing tests).

So the feature itself was already implemented in the "calendar chat automation"
commit. What the ticket's Definition of Done still needed was the **named test
coverage** proving each acceptance criterion.

## How we solved it
- **Un-broke the branch.** Based `feature/E0-chat-assistant-core` on the clean
  `f994cb2` (the broken `stash changes` commit stays on `feature/external-frontend`
  for the E1/auth work it belongs to). Saved the one at-risk uncommitted delta to a
  patch first. Result: 0 conflict markers, app imports, 82 tests pass.
- **Verified the flow is wired end-to-end** (no code change needed):
  - `automation/intent_router.py` — `_RULES` already route `weather`/`forecast`/
    `temperature` → `weather_current`/`weather_forecast`, and `near me`/`nearby`/
    `places`/`directions` → `maps_search_places`/`maps_get_directions`;
    `_extract_params` pulls `location`/`origin`/`destination` from the text.
  - `automation/intent_schemas.py` — schemas for all four tools, each with a
    required `location` (weather) / `query` (places) slot.
  - `integrations/google/{weather,maps}_connector.py` + `registry.py` — connectors
    registered (read-only), tools auto-derived by `tool_registry.py`.
- **Added the missing tests** from the ticket's test plan:
  - `tests/test_automation_api.py::test_interpret_suggests_weather_tool`
  - `tests/test_automation_api.py::test_interpret_suggests_maps_tool`
  - `tests/test_collect_flow.py::test_collect_weather_asks_for_location_if_missing`

## Acceptance criteria — result
- [x] **Weather query → formatted answer** — `test_interpret_suggests_weather_tool` +
  `test_read_intent_completes_from_first_message` (returns `weather_current`, `read`
  mode, extracted `location`); `weather_connector.read_current` shapes the answer.
- [x] **Places "near me" → maps results** — `test_interpret_suggests_maps_tool` +
  `test_directions_extracts_origin_and_destination` + the maps execute test.
- [x] **Write intent + approval → executes** — `test_execute_write_returns_preview_then_approve`.
- [x] **Unsupported/ambiguous → clarifying question, not error dump** —
  `test_collect_weather_asks_for_location_if_missing`, `test_offtopic_message_refuses_and_lists_capabilities`,
  `test_unconfigured_feature_returns_friendly_unavailable`.
- [x] **Write intent + no approval → no mutation** — preview-then-approve flow;
  execute requires `confirmed=True` (`execution_policy.py` gate).

## Tests
All green — full backend suite:

```
$ venv/bin/python -m pytest -p no:warnings   (in backend/)
85 passed in 1.85s      # 82 pre-existing + 3 new
```

## Notes / follow-ups
- **GitLab ticket status** not flipped automatically — our token is `read_api`
  (read-only). Needs an `api`-scope token to update #11 from here.
- **Profile-based location default** (the ticket's "if profile has a saved
  postcode, default before asking") is deferred — profiles land in **E2**. Today a
  missing location is asked for, which satisfies the acceptance criteria.
- **Weather/maps need `GOOGLE_MAPS_API_KEY`** configured; without it the chat
  returns a friendly "not set up" message (covered by a test) rather than erroring.
- The broken `stash changes` commit still needs proper conflict resolution when we
  start **E1** (it carries the auth/oauth work).

## Update — 2026-07-16 (live QA + two follow-on fixes)

Live-testing this ticket's chat flow at `localhost:8081/automation` surfaced two
real bugs and one infra/config issue, on top of what shipped 2026-07-07:

1. **Fixed — stale location silently reused as "here."** `collect_service.py`'s
   fallback to the last-pinged `UserLocation` (for "where am i" / "distance from
   here") never checked how old that fix was, so a location from hours/days ago
   could be presented as current. `location_service.py` already computed an
   `is_fresh` flag (≤15 min) that nothing consumed. Extracted it as a reusable
   `is_fresh()` helper and gated the fallback on it — a stale fix now falls back
   to `needs_location` (asks again) instead of guessing.
   Commit `fcb546f`. Tests: `test_where_am_i_with_fresh_stored_fix_uses_it_silently`,
   `test_where_am_i_with_stale_stored_fix_still_prompts` (`backend/tests/test_location.py`).
2. **Confirmed working, not a regression** — the zero-route `maps_get_directions`
   case (`found`/`summary` fields added in an earlier maps fix) renders as a plain
   sentence in the chat, not a raw JSON dump; verified live by replaying the exact
   failing query against the running backend.
3. **Open — Weather API blocked at the Google Cloud Console level**, not code.
   `weather_current`/`weather_forecast` return `502 upstream_service_error` /
   `403 ... requests to this API weather.googleapis.com ... are blocked`. The
   `GOOGLE_MAPS_API_KEY` was rotated (`backend/.env`, see comment there for why/when)
   and Maps/Places/Routes/Geocoding all now work live with the new key — only the
   Weather API is still missing from that key's API restrictions in Cloud Console.
   No code fix possible; needs Weather API added to the key's allow-list.

Full suite as of this update: **804 passed** (802 + 2 new location tests).

## Update — 2026-07-17 (bare weather query → current location)

"what is the weather now" (no place named) was asking *"which city?"* even when the
user's location was known — it should default to the current location like every
weather assistant. Fixed in `collect_service._resolve_here`: added a
`_DEFAULT_TO_HERE_IF_AVAILABLE = {"weather_current", "weather_forecast"}` set so a
bare weather query resolves to the user's location **only when one is actually
available** (fresh device fix / per-request coords). With NO location it falls
through to the normal "which city?" question rather than a permission dead-end —
so we infer when we can and ask when we can't, never guessing a place (honours the
no-hallucination rule). A named place (`"weather in Bengaluru"`) is untouched.

Tests (`backend/tests/test_location.py`):
`test_bare_weather_defaults_to_current_location_when_available`,
`test_bare_weather_uses_fresh_stored_location`,
`test_bare_weather_without_any_location_asks_for_a_city`; the existing
`test_collect_weather_asks_for_location_if_missing` still passes.

Also fixed a **pre-existing time-of-day-flaky test**
(`test_brief_api.py::test_brief_enriches_today_with_weather_and_travel`): its event
was set to `now + 3h`, which rolls into *tomorrow* when the suite runs within 3h of
UTC midnight, so the brief correctly filtered it out of "today's events" and the
travel card was empty. Clamped the event to end-of-day (UTC). Unrelated to the
weather change (it failed on a pristine tree too).

Full suite as of this update: **844 passed**.
