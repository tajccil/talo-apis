# US-E4-API-1 · Suggestions model and lifecycle API

> **Epic:** [E4 — Generic Suggestion Engine](E4-00-epic-generic-suggestion-engine.md) · Priority **P0** · Due **2026-08-08**  
> **Milestone:** Phase 2 — W5 Suggestion Engine · GitLab [#25](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/25)  
> **Branch:** `feature/E4-generic-suggestion-engine`  
> **Status:** ⬜ Todo

#### User story
**AS A** system
**I WANT** generic suggestion lifecycle
**SO THAT** all categories share one flow

#### Acceptance criteria
- Given rule fires when suggestion created then status generated
- Given view accept dismiss snooze endpoints then status transitions correctly
- Given snooze until passed when brief loads then resurfaced
- Given a status transition that doesn't make sense (e.g. dismissing an already-completed suggestion) then reject with a clear error, not a silent no-op

#### Context
First story in Epic E4's build chain (model → engine framework → rule plugins → AI ranking → stub plugins — see `US-E4-API-2` through `US-E4-API-5`, all layered on this model). Every suggestion category (calendar, travel, gift, tasks, term-date, etc.) shares this one lifecycle rather than each having bespoke state machines — that's the "generic" in the epic name.

#### Current codebase state
- No `Suggestion` model exists anywhere in `backend/app/models/` today.
- Depends conceptually on `US-E2-API-1` (family_members, for gift-reminder rules later) and `US-E3-API-1` (brief service, since suggestions surface on the brief) existing, but this story itself — the model and lifecycle API — has no hard blocking dependency and can start independently.

#### Scope
- In scope: `Suggestion` model with a lifecycle status field, `POST /api/suggestions/<id>/view|accept|dismiss|snooze` endpoints, snooze-resurfacing logic.
- Out of scope: the rule engine that actually generates suggestions (`US-E4-API-2`), AI ranking/copy (`US-E4-API-4`) — this story is purely the data model and lifecycle transitions, agnostic to how a suggestion gets created.

#### Technical approach
- New model `backend/app/models/suggestion.py::Suggestion` (standard pattern: UUID `_id`, `created_at`/`updated_at`, soft-delete via `deleted_at` per CAT 01):
  - `user_id`, `source` (e.g. `"calendar_schedule"`, `"gift_reminder"` — the rule plugin name, see `US-E4-API-2`'s plugin interface), `title`, `short_message`, `reason` (nullable until AI ranking fills it), `priority` (numeric or enum), `status` (`generated|displayed|viewed|accepted|dismissed|snoozed|completed|expired` — this exact state list matches the Functional Requirements' "State Management Needs" section), `snoozed_until` (nullable datetime), `metadata` (DictField, source-specific payload).
  - Status transition rules: only certain transitions are valid (e.g. can't dismiss a `completed` suggestion) — enforce in a `transition(new_status)` method on the model or in the service layer, not ad-hoc in each route.
- New blueprint `backend/app/api/suggestions.py` → `suggestions_bp` at `/api/suggestions`: `POST /<id>/view`, `/accept`, `/dismiss`, `/snooze` (body: `{"until": "<iso datetime>"}`), all `@login_required`, scoped to `g.current_user`.
- Snooze resurfacing: whatever consumes suggestions for the brief (`US-E4-API-2`'s engine) must query `status="snoozed" AND snoozed_until <= now()` as eligible-to-resurface, not just `status="generated"` — document this contract here since `US-E4-API-2` builds on it.

#### Test plan
New `backend/tests/test_suggestions_api.py`:
- `test_suggestion_lifecycle_view_accept`
- `test_suggestion_lifecycle_dismiss`
- `test_suggestion_snooze_sets_snoozed_until`
- `test_suggestion_snooze_resurfaces_after_time_passes`
- `test_suggestion_rejects_invalid_transition` (e.g. dismiss after completed)
- `test_suggestion_scoped_to_user` (can't act on another user's suggestion)

#### Manual verification
```bash
curl -X POST http://localhost:5000/api/suggestions/<id>/snooze -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"until":"2026-08-01T09:00:00Z"}'
### Expect 200, status="snoozed"; after that time, the suggestion is eligible again per whatever query the engine uses
```

#### Definition of done
- [ ] All acceptance criteria pass (automated tests green)
- [ ] `API_DOCUMENTATION.md` entries added for all four lifecycle endpoints
- [ ] No P0/P1 bugs open
- [ ] MR targets `stage`, branch `feature/25-suggestions-model-lifecycle-api`

#### Dependencies
- Blocks: US-E4-API-2 (engine framework builds on this model), US-E5-API-1 (activity log links by suggestion_id), US-E2-API-3 (erasure cascades this model), talo-native#25 (SuggestionCard component)

#### Details
| Field | Value |
|-------|-------|
| Epic | E4 — Generic Suggestion Engine |
| Repo | talo-apis |
| Week | W5 |
| Deadline | 2026-08-08 |
| Deliverables | models/suggestions; POST view accept dismiss snooze |

#### Development workflow (CAT 10)
- Branch: `feature/<issue-iid>-<short-slug>` (use GitLab issue IID after creation)
- MR target: `stage` (requires approver review per CortexCraft CI/CD standard)
- Definition of done: all acceptance criteria pass; no P0/P1 bugs

#### Standards applicable
- [ ] CAT 01 (Mongo)
- [ ] CAT 15 (API)

---
_Assigned by **tajccil** per Phase 2 plan. Source: `talo/epics-and-stories.csv`._

---

## Definition of Done (local workflow)

- [ ] Implementation complete
- [ ] All acceptance criteria above verified
- [ ] Tests written and passing (all test cases green)
- [ ] Committed on branch `feature/E4-generic-suggestion-engine` and pushed to GitLab
- [ ] Ticket [#25](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/25) status updated

