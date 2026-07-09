# US-E1-API-5 · Calendar aggregator and unified events API

> **Epic:** [E1 — Auth and Calendar Foundation](E1-00-epic-auth-and-calendar-foundation.md) · Priority **P0** · Due **2026-07-25**  
> **Milestone:** Phase 2 — W3 Apple + Brief v1 · GitLab [#17](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/17)  
> **Branch:** `feature/E1-auth-and-calendar-foundation`  
> **Status:** ⬜ Todo

#### User story
**AS A** user
**I WANT** merged calendar events from all connected providers
**SO THAT** Daily Brief shows complete schedule

#### Acceptance criteria
- Given Google Outlook and iOS sync when GET /api/calendar/events then merged sorted events
- Given duplicate events when merge then dedupe by time and title
- Given a provider call fails (e.g. Microsoft Graph times out) then the endpoint still returns events from the providers that succeeded, not a full failure (mirrors the brief's "API fail then brief still loads" requirement)
- Given no calendars connected then an empty `events: []` list, not an error

#### Context
This is the single most depended-upon story in the backlog: `US-E3-API-1` (brief service) and `talo-native#24` (calendar week view) both consume `GET /api/calendar/events` directly. It defines the canonical event shape used everywhere else.

#### Current codebase state
- `backend/app/integrations/google/calendar_connector.py` already exists and can list Google events. Microsoft (`US-E1-API-3`) and iOS EventKit sync (`US-E1-API-6`) are sibling stories in this same epic — this story is the aggregation layer sitting on top of all three.
- No `calendar_aggregator.py` or `GET /api/calendar/events` route exists yet.
- **If Microsoft/iOS sources aren't implemented yet when this lands**: build the aggregator to accept a list of source-fetcher functions and merge/dedupe/sort generically; wire in whichever sources exist today (Google) and leave the interface ready for the others rather than hardcoding "Google only" logic that has to be rewritten later.

#### Scope
- In scope: `calendar_aggregator.py` merging events from all connected sources for a user, dedup logic, `GET /api/calendar/events?start=&end=` route.
- Out of scope: write access (create/update/cancel events) — that's existing automation-hub capability (`calendar_connector.py` write methods), not part of this read-aggregation story. Caching (mentioned in NFRs as "cached weather/routes per user/day") — apply that in the brief service that consumes this, not here.

#### Technical approach
- New `backend/app/calendar/calendar_aggregator.py::get_unified_events(user, start, end) -> list[dict]`:
  - For each `ConnectedAccount` the user has (`provider in ("google","microsoft")`) plus any iOS-synced events (from `US-E1-API-6`'s storage), fetch events in `[start, end]`.
  - Normalize to a common shape: `{"id","title","start_time","end_time","location","provider"}` — this is the SAME shape used in `US-E3-API-1`'s brief envelope `events[]` field; don't invent a second shape.
  - Dedup: group by `(start_time, title.lower().strip())`, keep one (prefer the provider order Google > Microsoft > iOS, arbitrary but consistent).
  - Sort by `start_time` ascending.
  - Wrap each provider fetch in a try/except so one provider's failure doesn't kill the whole aggregation — log and continue.
- New route in `backend/app/api/` (new `calendar.py` or extend an existing blueprint): `GET /api/calendar/events?start=<iso>&end=<iso>`, `@login_required`, calls `get_unified_events`.

#### Test plan
New `backend/tests/test_calendar_aggregator.py`:
- `test_get_unified_events_merges_multiple_providers` (mock two provider fetchers returning different events)
- `test_get_unified_events_dedupes_same_time_and_title`
- `test_get_unified_events_sorted_by_start_time`
- `test_get_unified_events_continues_when_one_provider_fails` (mock one fetcher raising, assert the other's events still return)
- `test_get_unified_events_empty_when_no_connections`

#### Manual verification
```bash
curl -H "Authorization: Bearer $TOKEN" "http://localhost:5000/api/calendar/events?start=2026-07-11&end=2026-07-18"
### Expect 200, merged+sorted events array
```

#### Definition of done
- [ ] All acceptance criteria pass (automated tests green)
- [ ] `API_DOCUMENTATION.md` entry added for `GET /api/calendar/events`
- [ ] No P0/P1 bugs open
- [ ] MR targets `stage`, branch `feature/17-calendar-aggregator-unified-events`

#### Dependencies
- Depends on: US-E1-API-3 (Microsoft), US-E1-API-6 (iOS EventKit) — for full multi-source coverage, but can ship with Google-only support first if those aren't ready
- Blocks: US-E3-API-1 (brief service), talo-native#24 (live calendar week view)

#### Details
| Field | Value |
|-------|-------|
| Epic | E1 — Auth and Calendar Foundation |
| Repo | talo-apis |
| Week | W3 |
| Deadline | 2026-07-25 |
| Dependencies | US-E1-API-3 |
| Deliverables | calendar_aggregator.py; GET /api/calendar/events |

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
- [ ] Committed on branch `feature/E1-auth-and-calendar-foundation` and pushed to GitLab
- [ ] Ticket [#17](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/17) status updated

