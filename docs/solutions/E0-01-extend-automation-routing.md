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
