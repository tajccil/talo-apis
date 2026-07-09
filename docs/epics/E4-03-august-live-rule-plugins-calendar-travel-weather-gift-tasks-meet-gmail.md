# US-E4-API-3 · August live rule plugins calendar travel weather gift tasks meet gmail

> **Epic:** [E4 — Generic Suggestion Engine](E4-00-epic-generic-suggestion-engine.md) · Priority **P1** · Due **2026-08-08**  
> **Milestone:** Phase 2 — W5 Suggestion Engine · GitLab [#27](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/27)  
> **Branch:** `feature/E4-generic-suggestion-engine`  
> **Status:** ⬜ Todo

#### User story
**AS A** user
**I WANT** relevant proactive suggestions
**SO THAT** TALO helps before I ask

#### Acceptance criteria
- Given back-to-back meetings when calendar rule fires then candidate created
- Given long travel when travel_time fires
- Given child birthday minus 7 when gift_reminder fires
- Given overdue task when tasks_due fires
- Given none of the trigger conditions are met for any rule then no candidates are created (regression guard against always-firing rules)

#### Context
Implements real rule plugins against the interface `US-E4-API-2` defines. This is the story that actually makes the suggestion engine useful for the August MVP — without it, `US-E4-API-2`'s engine always returns `None`.

#### Current codebase state
- Depends on `US-E4-API-2`'s `SuggestionRule` interface and `suggestion_rules/` package existing.
- `gift_reminder` needs `FamilyMember.date_of_birth` from `US-E2-API-1`. `gmail_time_sensitive` needs the existing Gmail connector (`app/integrations/google/gmail_connector.py`, already built). `meet_upcoming` needs the existing Meet connector. `term_date` needs `US-E8-API-1`'s extracted term dates on `family_members` — if that story isn't done yet, register the plugin but have it always return `None` until the data exists, rather than blocking this whole story on E8.

#### Scope
- In scope: `calendar_schedule` (back-to-back meetings), `travel_time` (long commute before next event), `weather_context`, `gift_reminder` (birthday minus 7 days), `tasks_due` (overdue), `meet_upcoming`, `gmail_time_sensitive`, `term_date`, `public_holiday` — each as a module in `suggestion_rules/` implementing the `SuggestionRule` interface from `US-E4-API-2`.
- Out of scope: AI ranking/copy (`US-E4-API-4`) — these rules just produce candidates with a plain `title`/`short_message`, AI personalization happens after.

#### Technical approach
- One file per rule under `backend/app/automation/suggestion_rules/` (e.g. `calendar_schedule.py`, `gift_reminder.py`, ...), each exporting a class/instance implementing `evaluate(user, brief_context) -> Suggestion | None` per the `US-E4-API-2` contract.
- `calendar_schedule`: inspect `brief_context["events"]` for two events with a gap under some threshold (e.g. 15 min) → fire.
- `travel_time`: reuse whatever travel-duration data `US-E3-API-2` already computed for the brief rather than recomputing.
- `gift_reminder`: query `FamilyMember.objects(user_id=user.id, date_of_birth__ne=None)`, check if any `date_of_birth`'s month/day is exactly 7 days out.
- `tasks_due`: reuse the existing Google Tasks connector (`app/integrations/google/tasks_connector.py`) to check for overdue items.
- Register all in `suggestion_rules/__init__.py::REGISTERED_RULES`.

#### Test plan
New `backend/tests/test_suggestion_rules.py`, one test class per rule:
- `test_calendar_schedule_fires_on_back_to_back_events`
- `test_calendar_schedule_does_not_fire_with_gaps`
- `test_travel_time_fires_on_long_commute`
- `test_gift_reminder_fires_seven_days_before_birthday`
- `test_gift_reminder_does_not_fire_outside_window`
- `test_tasks_due_fires_on_overdue_task`
- (similar pairs for weather_context, meet_upcoming, gmail_time_sensitive, public_holiday)
- `test_no_rules_fire_when_no_trigger_conditions_met` — full engine run with a "quiet" context, assert zero candidates.

#### Manual verification
Seed a test user with a birthday 7 days out and two back-to-back calendar events, call the brief endpoint, confirm exactly one suggestion (per `US-E4-API-2`'s single-selection behavior) appears with a plausible source.

#### Definition of done
- [ ] All acceptance criteria pass (automated tests green)
- [ ] Any rule blocked on an unbuilt dependency (e.g. term_date on E8) registers safely and simply never fires, documented with a comment
- [ ] No P0/P1 bugs open
- [ ] MR targets `stage`, branch `feature/27-august-live-rule-plugins`

#### Dependencies
- Depends on: US-E4-API-2 (plugin interface), US-E2-API-1 (gift_reminder), various existing connectors (tasks_due, gmail_time_sensitive, meet_upcoming)

#### Details
| Field | Value |
|-------|-------|
| Epic | E4 — Generic Suggestion Engine |
| Repo | talo-apis |
| Week | W5 |
| Deadline | 2026-08-08 |
| Dependencies | US-E4-API-2; connectors |
| Deliverables | calendar_schedule; travel_time; weather_context; gift_reminder; tasks_due; meet_upcoming; gmail_time_sensitive; term_date; public_holiday |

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
- [ ] Committed on branch `feature/E4-generic-suggestion-engine` and pushed to GitLab
- [ ] Ticket [#27](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/27) status updated

