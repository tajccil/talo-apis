# US-E2-API-1 · Profiles and family_members MongoDB models

> **Epic:** [E2 — Onboarding and Household Profile](E2-00-epic-onboarding-and-household-profile.md) · Priority **P0** · Due **2026-07-18**  
> **Milestone:** Phase 2 — W2 Profile + Microsoft · GitLab [#19](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/19)  
> **Branch:** `feature/E2-onboarding-and-household-profile`  
> **Status:** ⬜ Todo

#### User story
**AS A** system
**I WANT** household data persisted
**SO THAT** downstream features use real context

#### Acceptance criteria
- Given PUT /api/profile when valid payload then profiles saved
- Given family member CRUD then rows linked to user_id
- Given new document when created then UUID _id created_at updated_at set
- Given family member delete when requested then soft-delete via deleted_at not hard delete
- Given default query when listing then deleted_at IS NULL filter applied
- Given a profile PUT missing required fields (e.g. no display name) then 400 with a structured error, not a partial save

#### Context
Foundational data model for the entire product — nearly every later epic (E3 personalisation, E4 gift-reminder rules by `date_of_birth`, E8 term dates on `family_members`) reads `Profile`/`FamilyMember`. This is the first story in Epic E2 and has no upstream dependency, so it should land early in W2.

#### Current codebase state
- No `profiles` or `family_members` models exist anywhere in `backend/app/models/` today (confirmed: only `user.py`, `connected_account.py`, `automation_workflow.py`, `automation_run.py`, `audit_log.py`).
- Existing model pattern to copy exactly: MongoEngine `Document` subclass, `meta = {"collection": ..., "indexes": [...]}`, `to_public_dict()` serializer, UUID `_id` (check how `AuditLog`/`ConnectedAccount` generate their id — likely MongoEngine's default `ObjectId` unless the codebase has a custom UUID primary key pattern; verify by reading `connected_account.py` before assuming), `created_at`/`updated_at` timestamps, soft-delete via `deleted_at` (CAT 01 standard, referenced explicitly in the AC).
- No blocking dependency.

#### Scope
- In scope: `Profile` model (one per user, household-level: display name, partner name if present), `FamilyMember` model (many per user: name, relationship, `date_of_birth`, `school`), `GET`/`PUT /api/profile`, `GET`/`POST`/`PATCH`/`DELETE /api/family-members`.
- Out of scope: locale/country/postcode fields (that's `US-E2-API-2`, layered on top of this model), erasure cascade logic (`US-E2-API-3`).

#### Technical approach
- New `backend/app/models/profile.py::Profile`: `user_id` (unique — one profile per user), `display_name`, `partner_name` (optional), `created_at`, `updated_at`, `deleted_at`.
- New `backend/app/models/family_member.py::FamilyMember`: `user_id`, `name`, `relationship` (e.g. "child", "partner"), `date_of_birth` (optional), `school` (optional, string), `created_at`, `updated_at`, `deleted_at`.
- New blueprint `backend/app/api/profile.py` → `profile_bp` at `/api/profile`: `GET ""` (404 if none, or auto-create empty on first access — decide and document), `PUT ""` (upsert).
- New blueprint `backend/app/api/family_members.py` → `family_members_bp` at `/api/family-members`: `GET ""` (filtered `deleted_at=None`), `POST ""`, `PATCH /<id>`, `DELETE /<id>` (sets `deleted_at`, does not call `.delete()`).
- All queries scoped to `g.current_user` — never trust a `user_id` from the request body (Security Requirements: "user-scoped queries on all profile/calendar/suggestion data").

#### Test plan
New `backend/tests/test_profile_api.py` and `test_family_members_api.py`:
- `test_put_profile_creates_and_updates`
- `test_put_profile_rejects_missing_required_fields`
- `test_family_member_crud_scoped_to_user`
- `test_family_member_delete_is_soft_not_hard`
- `test_family_member_list_excludes_soft_deleted`
- `test_family_member_cannot_access_other_users_rows`

#### Manual verification
```bash
curl -X PUT http://localhost:5000/api/profile -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"display_name":"Lucy"}'
curl -X POST http://localhost:5000/api/family-members -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"name":"Sam","relationship":"child","date_of_birth":"2018-05-01"}'
curl -X DELETE http://localhost:5000/api/family-members/<id> -H "Authorization: Bearer $TOKEN"
curl http://localhost:5000/api/family-members -H "Authorization: Bearer $TOKEN"  # deleted one excluded
```

#### Definition of done
- [ ] All acceptance criteria pass (automated tests green)
- [ ] `API_DOCUMENTATION.md` entries added for all new endpoints
- [ ] No P0/P1 bugs open
- [ ] MR targets `stage`, branch `feature/19-profiles-family-members-models`

#### Dependencies
- Blocks: US-E2-API-2 (locale fields), US-E2-API-3 (erasure), US-E3-API-3 (personalised greeting), US-E4-API-3 (gift reminder rule), US-E8-API-1 (term dates on family_members), talo-native#19 (onboarding wiring)

#### Details
| Field | Value |
|-------|-------|
| Epic | E2 — Onboarding and Household Profile |
| Repo | talo-apis |
| Week | W2 |
| Deadline | 2026-07-18 |
| Deliverables | models/profiles; family_members; GET PUT /api/profile; /api/family-members |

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
- [ ] Committed on branch `feature/E2-onboarding-and-household-profile` and pushed to GitLab
- [ ] Ticket [#19](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/19) status updated

