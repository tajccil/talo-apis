# US-E2-API-1 · Profiles and family_members MongoDB models

> **Ticket:** [E2-01](../epics/E2-01-profiles-and-family-members-mongodb-models.md) · GitLab [#19](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/19)
> **Epic:** E2 — Onboarding and Household Profile · **Branch:** `feature/E2-onboarding-and-household-profile`
> **Completed:** 2026-07-17 · **Status:** ✅ Done

## The task / issue
Foundational household-context records: a household `Profile` (one per user)
and `FamilyMember` rows (partner/child/other), with a REST API for each,
scoped per-user.

## What we found
Neither model nor API existed yet — this was the first onboarding/household
story to land.

## How we solved it
- **`app/models/profile.py::Profile`** — one per user (`user_id` unique),
  `display_name` required, locale/country/postcode fields (see US-E2-API-2),
  soft-delete via `deleted_at`.
- **`app/models/family_member.py::FamilyMember`** — `relationship`
  (partner/child/other), optional `date_of_birth`/`school`, per-user, soft-delete.
- **`app/services/profile_service.py`**, **`family_member_service.py`** — upsert/
  CRUD logic shared between the API layer and (later) the erasure cascade.
- **`app/api/profile.py`** (`GET`/`PUT /api/profile`) and
  **`app/api/family_members.py`** (`GET`/`POST`/`PATCH`/`DELETE
  /api/family-members`) — every route scoped to `g.current_user`, never a
  `user_id` read from the request body.
- This same commit also laid the groundwork for erasure (`ErasureAudit` +
  the original `erasure_service.py`) and a `User.session_epoch` claim, since
  session invalidation is a shared primitive both erasure and this story's
  soft-delete model needed.

## Acceptance criteria — result
- [x] Profile CRUD scoped per-user → `test_profile_api.py`
- [x] FamilyMember CRUD, soft-delete (not hard) → `test_family_members_api.py`
- [x] Missing required field → structured 400, not a partial save → both files
- [x] Cross-user isolation (can't see/edit another user's rows) → both files

## Tests
`backend/tests/test_profile_api.py` + `test_family_members_api.py` — CRUD,
soft-delete, cross-user isolation, missing-field validation, all passing.

## Notes / follow-ups
- US-E2-API-2 (locale/country/postcode) and US-E2-API-3 (erasure) both build
  directly on the models introduced here.
