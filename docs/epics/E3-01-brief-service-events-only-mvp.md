# US-E3-API-1 · Brief service events-only MVP

> **Epic:** [E3 — Daily Brief Home and Personalization](E3-00-epic-daily-brief-home-and-personalization.md) · Priority **P0** · Due **2026-07-11**  
> **Milestone:** Phase 2 — W1 Foundation · GitLab [#22](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/22)  
> **Branch:** `feature/E3-daily-brief-home-and-personalization`  
> **Status:** ⬜ Todo

#### User story
**AS A** user
**I WANT** today's events available from a brief API
**SO THAT** the home screen can load live data instead of mocks

#### Context
Part of Epic E3 (Daily Brief Home & Personalization), the MVP-critical first slice: events only, no weather/travel/greeting yet (those land in US-E3-API-2 and US-E3-API-3). Consumed by native's `US-E3-NAT-1` (`useDailyBrief` hook).

#### Current codebase state
- No `app/api/brief.py` or brief blueprint exists yet — this story creates it.
- **Blocked on `US-E1-API-5`** (calendar aggregator): this endpoint is a thin wrapper over whatever `calendar_aggregator.py` exposes. If US-E1-API-5 isn't merged yet, coordinate sequencing or land a stub that returns `events: []` behind a `# TODO(US-E1-API-5)` comment rather than blocking — do not fake data.
- Existing patterns to follow (see `app/api/maps.py`, `app/api/connections.py` for reference):
  - Blueprint per domain: `Blueprint("brief", __name__, url_prefix="/api/brief")`, registered in `app/__init__.py::_register_blueprints`.
  - Auth: decorate the route with `@login_required` (from `app/auth/session.py`), read the user via `g.current_user` — never trust a user id from the request body/query string.
  - Errors: structured JSON per CAT 15 — `{"error": "<code>", "message": "...", "request_id": "..."}`, not bare strings.

#### Scope
- In scope: `GET /api/brief/daily`, events-only, one blueprint + one service function.
- Out of scope (later stories): weather (`US-E3-API-2`), travel (`US-E3-API-2`), greeting template (`US-E3-API-3`), suggestions (`US-E4-API-2`). **Design the response envelope now so those are additive fields, not breaking changes** — see contract below.

#### Technical approach
- New file `backend/app/brief/brief_service.py`: `get_daily_brief(user, date=None) -> dict`. Mirrors the `api/automation.py` (thin) + `automation/*.py` (logic) split already used in this codebase — keep HTTP concerns out of the service function so it's unit-testable without a Flask request context.
- New file `backend/app/api/brief.py`:
  ```python
  brief_bp = Blueprint("brief", __name__, url_prefix="/api/brief")

  @brief_bp.get("/daily")
  @login_required
  def daily_brief():
      brief = get_daily_brief(g.current_user, date=request.args.get("date"))
      return jsonify(brief), 200
  ```
- Register `brief_bp` in `app/__init__.py::_register_blueprints`.
- `get_daily_brief` calls into the calendar aggregator (function name TBD by US-E1-API-5, expected shape: `list[CalendarEvent]` sorted by `start_time`) and filters to `date` (default: user's local today — use `profile.country_code`/timezone if available from US-E2-API-2, else UTC today as a fallback documented in a code comment).
- **Response envelope** (stable contract — additive fields only across E3):
  ```json
  {
    "date": "2026-07-11",
    "events": [
      {"id": "...", "title": "...", "start_time": "2026-07-11T09:00:00Z", "end_time": "...", "location": "...", "provider": "google"}
    ],
    "weather": null,
    "travel": null,
    "greeting": null,
    "suggestions": []
  }
  ```
  (`events[]` shape matches whatever `US-E1-API-5` defines for `GET /api/calendar/events` — do not invent a second event schema.)
- No new MongoEngine model needed — this reads through the aggregator, no persistence.

#### Test plan
New file `backend/tests/test_brief_api.py`, pytest + mongomock, following `conftest.py` fixtures (`app`, `client`, `make_user`, `auth_headers`, `connect_account`):
- `test_daily_brief_requires_auth` — no `Authorization` header → 401.
- `test_daily_brief_returns_today_events_only` — seed events for today + tomorrow via a fake/mocked aggregator, assert only today's events in the response.
- `test_daily_brief_empty_when_no_calendar_connected` — no `ConnectedAccount` → 200 with `events: []`, not an error.
- `test_daily_brief_events_sorted_by_start_time` — seed out-of-order events, assert response is sorted.
- `test_daily_brief_response_envelope_has_null_placeholders` — asserts `weather`/`travel`/`greeting` keys exist and are `null` (locks the contract for native to build against before those stories land).

#### Manual verification
```bash
curl -H "Authorization: Bearer $TOKEN" http://localhost:5000/api/brief/daily
### Expect 200, events for today only, weather/travel/greeting: null
curl http://localhost:5000/api/brief/daily
### Expect 401 {"error": "unauthorized", ...}
```

#### Definition of done
- [ ] All acceptance criteria above pass (automated tests green)
- [ ] `API_DOCUMENTATION.md` updated with a `### GET /api/brief/daily` entry (Auth required: Yes, Request, Response JSON blocks) matching the existing doc convention
- [ ] No P0/P1 bugs open
- [ ] MR targets `stage`, branch `feature/22-brief-events-mvp`

#### Dependencies
- Blocked by: `US-E1-API-5` (calendar aggregator + unified events API) — coordinate before or during, don't silently diverge on the event schema
- Blocks: `US-E3-NAT-1` (native `useDailyBrief` hook consumes this exact envelope)

---

## Definition of Done (local workflow)

- [ ] Implementation complete
- [ ] All acceptance criteria above verified
- [ ] Tests written and passing (all test cases green)
- [ ] Committed on branch `feature/E3-daily-brief-home-and-personalization` and pushed to GitLab
- [ ] Ticket [#22](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/22) status updated

