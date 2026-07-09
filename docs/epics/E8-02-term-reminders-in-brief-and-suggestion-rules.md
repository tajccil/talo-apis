# US-E8-API-2 · Term reminders in brief and suggestion rules

> **Epic:** [E8 — School Term Dates via Chat](E8-00-epic-school-term-dates-via-chat.md) · Priority **P2** · Due **2026-08-22**  
> **Milestone:** Phase 2 — W7 Paywall + Deploy · GitLab [#35](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/35)  
> **Branch:** `feature/E8-school-term-dates-via-chat`  
> **Status:** ⬜ Todo

#### User story
**AS A** parent
**I WANT** upcoming term dates in brief
**SO THAT** I plan around school

#### Acceptance criteria
- Given term_dates on child when brief loads then termReminders shown
- Given term_date rule when upcoming then suggestion candidate
- Given a child has no `term_dates` set then `termReminders` is an empty list, not an error or missing key (keeps the brief envelope's additive-fields contract from `US-E3-API-1`)
- Given multiple children with upcoming term dates then `termReminders` includes one entry per upcoming date, sorted soonest-first
- Given the suggestion engine already has a higher-priority candidate this brief load then `term_date` still only ever contributes a *candidate* — the engine (not this rule) enforces the "max one suggestion" rule from `US-E4-API-2`

#### Context
Feature 11 (School Term Dates) — this is the **P2 "Future / Lower confidence"** half of Epic E8 (per the MVP Definition table), split out from the P1 extraction flow (`US-E8-API-1`) because it depends on infrastructure from two other epics landing first: the Daily Brief envelope (`US-E3-API-1`) and the generic suggestion engine + rule plugin framework (`US-E4-API-2`/`US-E4-API-3`). This story does not redefine either of those — it adds one additive field to the existing brief response and one new rule plugin to the existing registry, per `US-E4-API-3`'s deliverables list which already names `term_date` alongside `calendar_schedule`, `travel_time`, `gift_reminder`, etc.

#### Current codebase state
Three blocking dependencies, all currently unbuilt per the codebase maps:
- **`US-E8-API-1`** — must land first; this story reads the `family_members.term_dates` field that story adds.
- **`US-E3-API-1`** — `backend/app/brief/brief_service.py` and its response envelope (`{"date", "events", "weather", "travel", "greeting", "suggestions"}`) don't exist yet. This story adds `termReminders` as one more additive key to that same envelope — do not invent a separate brief endpoint.
- **`US-E4-API-2`/`US-E4-API-3`** — `suggestion_engine.py` and the `suggestion_rules/` plugin directory don't exist yet, so the exact plugin function signature is defined by those stories, not this one. If those stories haven't landed when this one starts, write `term_date.py` against the interface they define (e.g. an `evaluate(user, context) -> Candidate | None`-shaped function per the plugin framework), and if the registry itself doesn't exist yet, land the rule module with a `# TODO(US-E4-API-2): register once suggestion_rules registry exists` rather than wiring it into a fake registry.

#### Scope
- In scope: adding `termReminders` to `get_daily_brief()`'s return value; adding one new file to `suggestion_rules/` implementing the `term_date` rule plugin against whatever interface `US-E4-API-2` defines.
- Out of scope: the brief envelope's other fields, the suggestion engine's ranking/AI-copy logic (`US-E4-API-4`), the extraction/confirm flow (`US-E8-API-1`), any other rule plugin.

#### Technical approach
- Modify `backend/app/brief/brief_service.py::get_daily_brief(user, date=None)`: after loading the user's `family_members`, compute `termReminders` — for each child, filter `term_dates` where `start_date` (term start) or `end_date` (term end) falls within an upcoming window (e.g. next 14 days; make this a named constant, not a magic number scattered inline), sort ascending by the nearer of the two dates. Shape:
  ```json
  "termReminders": [
    {"family_member_id": "abc123", "child_name": "Jamie", "label": "Autumn Term", "start_date": "2026-09-01", "end_date": "2026-10-23", "days_until": 12}
  ]
  ```
  Add this as one more key alongside the existing `weather`/`travel`/`greeting`/`suggestions` placeholders — empty list `[]` when nothing upcoming, never `null` (distinguishing "no data source" `null` fields from "checked, nothing due" `[]`, consistent with `events: []`).
- New file `backend/app/automation/suggestion_rules/term_date.py` (path assumes `US-E4-API-2` puts rule plugins under `backend/app/automation/suggestion_rules/` per its deliverables — confirm the actual directory once that story lands, adjust only the path, not the logic): implements the shared plugin interface, evaluates the same "upcoming term date" window as the brief computation above, and returns a candidate (e.g. "Jamie's term starts in 12 days — plan the school run") when one is due, `None` otherwise.
- Register the new rule module wherever `US-E4-API-2`'s registry expects plugins to be registered (do not build a second registry).

#### Test plan
- Extend `backend/tests/test_brief_api.py` (created by `US-E3-API-1`) with:
  - `test_daily_brief_includes_term_reminders_when_upcoming` — seed a `family_members` doc with a `term_dates` entry starting in 5 days, assert it appears in `termReminders`.
  - `test_daily_brief_term_reminders_empty_when_no_upcoming_dates` — no term dates, or all outside the window → `termReminders: []`.
- New file `backend/tests/test_suggestion_rules_term_date.py`:
  - `test_term_date_rule_fires_when_term_starts_soon` — seed term date inside window, assert a candidate is returned.
  - `test_term_date_rule_no_candidate_when_no_upcoming_dates` — assert `None`/no candidate.
  - `test_term_date_rule_no_candidate_when_term_already_past` — date in the past → no candidate (guards against an off-by-window bug).

#### Manual verification
```bash
curl -H "Authorization: Bearer $TOKEN" http://localhost:5000/api/brief/daily
### Expect 200, "termReminders" present as a (possibly empty) array
```

#### Definition of done
- [ ] All acceptance criteria above pass (automated tests green)
- [ ] `API_DOCUMENTATION.md`'s `GET /api/brief/daily` entry updated to document the new `termReminders` field
- [ ] No P0/P1 bugs open
- [ ] MR targets `stage`, branch `feature/35-term-reminders-brief`
- [ ] Confirmed sequencing with `US-E8-API-1`, `US-E3-API-1`, and `US-E4-API-2`/`US-E4-API-3` (or landed the documented TODO instead of faking the registry/envelope)

#### Details

| Field | Value |
|-------|-------|
| Epic | E8 — School Term Dates via Chat |
| Repo | talo-apis |
| Week | W7 |
| Deadline | 2026-08-22 |
| Phase 2 features | 11 |
| Dependencies | US-E8-API-1; US-E4-API-3 |
| Deliverables | brief termReminders; term_date rule |

#### Development workflow (CAT 10)
- Branch: `feature/<issue-iid>-<short-slug>` (use GitLab issue IID after creation)
- MR target: `stage` (requires approver review per CortexCraft CI/CD standard)
- Definition of done: all acceptance criteria pass; no P0/P1 bugs

#### Standards applicable
- [ ] CAT 15 (API)
- [ ] CAT 12 (profile/children data)

---
_Assigned by **tajccil** per Phase 2 plan. Source: `talo/epics-and-stories.csv`._

---

## Definition of Done (local workflow)

- [ ] Implementation complete
- [ ] All acceptance criteria above verified
- [ ] Tests written and passing (all test cases green)
- [ ] Committed on branch `feature/E8-school-term-dates-via-chat` and pushed to GitLab
- [ ] Ticket [#35](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/35) status updated

