# US-E0-API-1 · Extend automation routing for weather maps calendar

> **Epic:** [E0 — Chat Assistant Core](E0-00-epic-chat-assistant-core.md) · Priority **P0** · Due **2026-07-11**  
> **Milestone:** Phase 2 — W1 Foundation · GitLab [#11](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/11)  
> **Branch:** `feature/E0-chat-assistant-core`  
> **Status:** ✅ Done (2026-07-07) · see [solution](../solutions/E0-01-extend-automation-routing.md)

#### User story
AS A product owner
I WANT chat to answer weather places and calendar queries
SO THAT users get one assistant for all domains

#### Acceptance criteria
- [ ] Given connected services when user asks weather then formatted answer returns
- [ ] Given places query when user asks near me then maps results return
- [ ] Given write intent when user approves then action executes
- [ ] Given an unsupported/ambiguous query then chat responds with a clarifying question, not an error dump
- [ ] Given a write intent when user does NOT approve then no mutation occurs (mirrors existing `execution_policy.py` approval gate)

#### Context
E0 is the MVP-critical foundation: TALO's chat is meant to be a single assistant across weather/maps/calendar/Gmail rather than siloed features. This story extends the existing automation stack (already live for Gmail/Calendar/Tasks/Contacts/Meet) to also route weather and Maps queries, and to recognize new domain keywords added by later epics (E3 brief, E4 suggestions reference the same "weather"/"travel" vocabulary).

#### Current codebase state
- `backend/app/automation/intent_router.py` already has a working rule-based router (`_RULES`: keyword-tuple → tool_name, `route()`, `_extract_params()`). Weather/Maps connectors already exist at `backend/app/integrations/google/weather_connector.py` and `.../maps_connector.py` (used today by `app/api/maps.py`), but they are NOT yet reachable from `intent_router.py`/`collect_service.py` — no rules point at them.
- `backend/app/automation/collect_service.py::collect()` is the multi-turn orchestrator behind `/api/automation/collect`; it already handles calendar-specific classification before falling back to `intent_router.route()`.
- No blocking dependency — this can start immediately in W1.

#### Scope
- In scope: add weather/maps keyword rules to `_RULES`, add `_extract_params` branches for the new tools, register the weather/maps tools in `tool_registry` (check `automation/tool_registry.py` for how existing tools are declared — likely auto-derived from connector `CAPABILITIES`), verify `/api/automation/interpret` and `/api/automation/collect` surface the new tools end-to-end.
- Out of scope: new UI, new connectors (weather/maps connectors already exist), brief-service integration (that's `US-E3-API-2`).

#### Technical approach
- `backend/app/automation/intent_router.py`: add rules like `(("weather","forecast","rain","temperature"), "weather_current")` and `(("nearby","near me","places","restaurant"), "maps_search")` — put these AFTER any more specific existing rules so generic weather/maps words don't shadow calendar/gmail matches.
- `backend/app/automation/intent_schemas.py`: add schema entries for the new tools if they require slot-filling (e.g. weather needs a location; if profile has a saved postcode, default before asking).
- No new model/endpoint — this rides the existing `/api/automation/interpret`, `/api/automation/collect`, `/api/automation/execute` routes in `backend/app/api/automation.py`.

#### Test plan
- `backend/tests/test_automation_api.py::test_interpret_suggests_weather_tool` — instruction "what's the weather today" → `weather_current` in suggestions.
- `backend/tests/test_automation_api.py::test_interpret_suggests_maps_tool` — instruction "restaurants near me" → `maps_search` in suggestions.
- `backend/tests/test_collect_flow.py::test_collect_weather_asks_for_location_if_missing` — no postcode on profile → `collect()` returns a location question.
- `backend/tests/test_collect_flow.py::test_collect_write_intent_requires_approval` — existing approval-gate behavior still holds for a write-classified intent (regression guard).

#### Manual verification
```bash
curl -H "Authorization: Bearer $TOKEN" -X POST http://localhost:5000/api/automation/interpret \
  -H "Content-Type: application/json" -d '{"instruction":"what is the weather like today"}'
### Expect: suggestions include {"tool":"weather_current",...}
```

#### Definition of done
- [ ] All acceptance criteria pass (automated tests green)
- [ ] `API_DOCUMENTATION.md` "All Tool Names Reference" table updated with new tool names
- [ ] No P0/P1 bugs open
- [ ] MR targets `stage`, branch `feature/11-extend-automation-weather-maps`

#### Dependencies
None — foundational, unblocks nothing else directly but E3/E4 reuse the same intent vocabulary.

#### Details
| Field | Value |
|-------|-------|
| Epic | E0 — Chat Assistant Core |
| Repo | talo-apis |
| Week | W1 |
| Deadline | 2026-07-11 |
| Phase 2 features | — |
| Deliverables | intent_router.py; collect_service.py; automation API |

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

- [x] Implementation complete (feature already present; completed test coverage)
- [x] All acceptance criteria above verified (mapped to tests in the solution doc)
- [x] Tests written and passing — 85 passed, 0 failed (added 3 named tests)
- [x] Committed on branch `feature/E0-chat-assistant-core` (`bf4ecdf`) — push pending your OK
- [ ] Ticket [#11](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/11) status updated _(needs `api`-scope token; current token is read-only)_

