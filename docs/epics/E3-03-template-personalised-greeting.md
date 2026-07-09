# US-E3-API-3 · Template personalised greeting

> **Epic:** [E3 — Daily Brief Home and Personalization](E3-00-epic-daily-brief-home-and-personalization.md) · Priority **P1** · Due **2026-07-25**  
> **Milestone:** Phase 2 — W3 Apple + Brief v1 · GitLab [#24](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/24)  
> **Branch:** `feature/E3-daily-brief-home-and-personalization`  
> **Status:** ⬜ Todo

#### User story
**AS A** user
**I WANT** greeting with my name and event count
**SO THAT** brief feels personal

#### Acceptance criteria
- Given profile name when brief generated then template includes name and real event context
- Given no display name on profile (name not yet set during onboarding) then greeting falls back to a generic phrasing — never renders `"Hi undefined"`/`"Hi null"` or an empty name
- Given zero events today then greeting still renders (e.g. "free day" phrasing), not an empty string or an error
- Given time-of-day when brief is generated then greeting reflects morning/afternoon/evening (matches existing native `formatGreeting()` behavior in `app/home-return.tsx`, which currently generates the greeting client-side from local time only)

#### Context
Third and final slice of Epic E3's brief API MVP. Adds the `greeting` field to the envelope established in `US-E3-API-1` (talo-apis#22). Today, `app/home-return.tsx` in talo-native has a client-only `formatGreeting()` (time-of-day only, no name, no event context) — this story moves greeting generation server-side so it can incorporate the user's real name and today's actual event count, and native can eventually retire its local version in favor of the API-provided string (tracked under `US-E3-NAT-1`/`US-E3-NAT-2`, not this story — this story only adds the field to the API contract).

#### Current codebase state
- `backend/app/brief/brief_service.py::get_daily_brief` exists (from #22) and sets `greeting = None` — this story fills it in.
- **Blocked on `US-E2-API-1`** (profiles model): there is no `profiles` MongoEngine model yet, so there's no persisted display name beyond `User.display_name` (from Google OAuth) in `backend/app/models/user.py`. If `US-E2-API-1` isn't merged yet, use `user.display_name` (already exists on `User`) as the name source and leave a `# TODO(US-E2-API-1): prefer profile.first_name once profiles model lands` comment — don't block on the full profile model, and don't fabricate a name if `display_name` is also empty (fall back to a name-less greeting, e.g. "Good morning! You have 3 events today.").
- No templating library is used anywhere else in this codebase (no Jinja2 usage found outside Flask's default availability) — a plain Python f-string/dict-based template function is consistent with the codebase's existing style (e.g. `intent_router.py`'s plain-function approach), not a new dependency.

#### Scope
- In scope: `backend/app/brief/templates.py` with a pure function that takes a name and event count (and time-of-day) and returns a greeting string; wiring it into `get_daily_brief`.
- Out of scope: AI-generated/personalized copy (that's `US-E4-API-4`'s suggestion AI ranking, a different field); localization/i18n of the greeting text (not called for in any NFR/acceptance criterion here — plain English is fine for the August UAT cohort per the Risks table's "global locale support" being scoped to weather/holidays/formatting, not greeting copy).

#### Technical approach
- New file `backend/app/brief/templates.py`:
  ```python
  def build_greeting(display_name: str | None, event_count: int, now=None) -> str:
      """Pure function: no I/O, easy to unit test in isolation."""
      now = now or datetime.utcnow()
      period = "morning" if now.hour < 12 else "afternoon" if now.hour < 18 else "evening"
      name_part = f", {display_name}" if display_name else ""
      if event_count == 0:
          return f"Good {period}{name_part}! You have a free day today."
      plural = "event" if event_count == 1 else "events"
      return f"Good {period}{name_part}! You have {event_count} {plural} today."
  ```
- Modify `backend/app/brief/brief_service.py::get_daily_brief`: after computing `events`, call `greeting = build_greeting(user.display_name, len(events))` and set it on the response dict.
- Response envelope addition (building on #22/#23's contract):
  ```json
  {
    "date": "2026-07-25",
    "events": [ ... ],
    "weather": null,
    "travel": null,
    "greeting": "Good morning, Alex! You have 3 events today.",
    "suggestions": []
  }
  ```

#### Test plan
New file `backend/tests/test_brief_greeting.py`, pytest:
- `test_build_greeting_includes_name_and_count` — `build_greeting("Alex", 3, now=<fixed morning datetime>)` → asserts name and count both present in the string.
- `test_build_greeting_no_name_falls_back` — `build_greeting(None, 2, now=...)` → asserts no `"None"`/`"undefined"` substring, still includes count.
- `test_build_greeting_zero_events` — `build_greeting("Alex", 0, now=...)` → asserts a non-empty "free day" style string, no `"0 events"`.
- `test_build_greeting_time_of_day_morning_afternoon_evening` — parametrized over three fixed `now` values, asserts the correct period word.
- `test_daily_brief_includes_greeting_field` (in `backend/tests/test_brief_api.py`, extending #22's suite) — full request via `client`/`auth_headers`/`make_user` fixtures, asserts `response.json()["greeting"]` is a non-null string containing the seeded user's `display_name`.

#### Manual verification
```bash
curl -H "Authorization: Bearer $TOKEN" http://localhost:5000/api/brief/daily
### Expect 200, "greeting": "Good morning, <display_name>! You have N events today."
```

#### Definition of done
- [ ] All acceptance criteria above pass (automated tests green)
- [ ] `API_DOCUMENTATION.md`'s `GET /api/brief/daily` entry updated to document the `greeting` field and its fallback behavior when no display name is set
- [ ] No P0/P1 bugs open
- [ ] MR targets `stage`, branch `feature/24-brief-greeting-template`

#### Dependencies
- Blocked by: `US-E2-API-1` (profiles model — use `User.display_name` as an interim source if not yet merged, per Current codebase state above)
- Blocks: `US-E3-NAT-1`/`US-E3-NAT-2` (native home screen can render the server greeting instead of its local `formatGreeting()`)

#### Details
| Field | Value |
|-------|-------|
| Epic | E3 — Daily Brief Home and Personalization |
| Repo | talo-apis |
| Week | W3 |
| Deadline | 2026-07-25 |
| Phase 2 features | 9 |
| Dependencies | US-E2-API-1 |
| Deliverables | brief/templates.py |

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
- [ ] Ticket [#24](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/24) status updated

