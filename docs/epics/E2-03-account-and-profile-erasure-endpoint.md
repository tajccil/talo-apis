# US-E2-API-3 · Account and profile erasure endpoint

> **Epic:** [E2 — Onboarding and Household Profile](E2-00-epic-onboarding-and-household-profile.md) · Priority **P2** · Due **2026-08-22**  
> **Milestone:** Phase 2 — W7 Paywall + Deploy · GitLab [#21](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/21)  
> **Branch:** `feature/E2-onboarding-and-household-profile`  
> **Status:** ⬜ Todo

#### User story
**AS A** user
**I WANT** to request deletion of my account and household data
**SO THAT** my data rights are respected

#### Acceptance criteria
- Given verified erasure request when DELETE /api/profile/erasure then profiles family_members suggestions activity_log cascaded
- Given erasure when complete then non-personal audit record written
- Given active session when erasure completes then all sessions invalidated
- Given the erasure request is for a user with children's data (family_members with date_of_birth) then this is treated as a full-severity deletion, no soft-retention of children's records beyond the standard audit trail (CAT 12 compliance)

#### Context
GDPR/data-rights endpoint, explicitly called out as a CAT 12 compliance requirement given TALO stores children's data (names, ages, schools). P2/lower priority in the schedule (W7) but legally load-bearing — flag to the team if legal/DPIA review hasn't happened by the time this is implemented.

#### Current codebase state
- Depends on models from `US-E2-API-1` (`Profile`, `FamilyMember`), `US-E4-API-1` (`Suggestion`), `US-E5-API-1` (`ActivityLog`) all existing — this story cascades deletes across all of them. If any of those models don't exist yet when this is implemented, the cascade for that collection simply has nothing to delete; don't block the whole endpoint on all four existing, but do implement the cascade generically enough to pick up new user-owned collections without a rewrite (e.g. iterate a list of `(Model, "user_id")` pairs rather than hardcoding four separate delete calls inline — though don't over-engineer a plugin system for four collections).
- No `/api/profile/erasure` route or "verified erasure request" flow exists yet — decide what "verified" means for this pilot (e.g. re-auth/password confirmation, or a confirmation email link) and document the choice in the MR since the source spec doesn't fully specify the verification mechanism.

#### Scope
- In scope: `DELETE /api/profile/erasure`, cascading hard-delete (not soft-delete — this is a genuine erasure request, distinct from the soft-delete pattern used for regular family-member removal) across `Profile`, `FamilyMember`, `Suggestion`, `ActivityLog` for the requesting user, session invalidation, a non-personal audit record (e.g. `{"event": "account_erased", "erased_at": ..., "hashed_user_id": ...}` — no PII in the audit row itself).
- Out of scope: `User`/`ConnectedAccount`/`AuditLog` (internal automation audit trail) deletion — confirm with the team whether the `User` record itself should be deleted or anonymized; the AC only names profiles/family_members/suggestions/activity_log explicitly, so treat `User` deletion as a follow-up decision, not assumed in scope here.

#### Technical approach
- New route in `backend/app/api/profile.py` (or a dedicated file): `DELETE /api/profile/erasure`, `@login_required`, requiring some verification step (re-confirm via request body field or a prior confirmation token — document the chosen mechanism).
- `erasure_service.py::erase_user_data(user)`: hard-delete rows from `Profile`, `FamilyMember`, `Suggestion` (once `US-E4-API-1` exists), `ActivityLog` (once `US-E5-API-1` exists) matching `user_id`; write one audit row with no PII; invalidate sessions (since sessions are stateless JWTs per `session.py`, "invalidation" likely means rotating/blacklisting — check if a token-blacklist mechanism exists; if not, this may require adding one, or accepting that existing tokens remain valid until natural expiry and documenting that limitation explicitly in the MR rather than silently shipping incomplete invalidation).

#### Test plan
New `backend/tests/test_erasure_api.py`:
- `test_erasure_requires_auth`
- `test_erasure_deletes_profile_and_family_members`
- `test_erasure_deletes_suggestions_and_activity_log`
- `test_erasure_writes_non_personal_audit_record`
- `test_erasure_invalidates_active_session` (or documents the limitation if true JWT invalidation isn't implemented)

#### Manual verification
```bash
curl -X DELETE http://localhost:5000/api/profile/erasure -H "Authorization: Bearer $TOKEN"
### Expect 200, then subsequent GET /api/profile with the same token fails (401 or 404)
```

#### Definition of done
- [ ] All acceptance criteria pass (automated tests green)
- [ ] `API_DOCUMENTATION.md` entry added
- [ ] Verification mechanism and session-invalidation approach explicitly documented in the MR
- [ ] CAT 12 compliance reviewed (children's data erasure) — flag if DPIA/legal sign-off hasn't happened
- [ ] No P0/P1 bugs open
- [ ] MR targets `stage`, branch `feature/21-account-profile-erasure`

#### Dependencies
- Depends on: US-E2-API-1 (Profile/FamilyMember), US-E4-API-1 (Suggestion), US-E5-API-1 (ActivityLog)

#### Details
| Field | Value |
|-------|-------|
| Epic | E2 — Onboarding and Household Profile |
| Repo | talo-apis |
| Week | W7 |
| Deadline | 2026-08-22 |
| Dependencies | US-E2-API-1 |
| Deliverables | DELETE /api/profile/erasure |

#### Development workflow (CAT 10)
- Branch: `feature/<issue-iid>-<short-slug>` (use GitLab issue IID after creation)
- MR target: `stage` (requires approver review per CortexCraft CI/CD standard)
- Definition of done: all acceptance criteria pass; no P0/P1 bugs

#### Standards applicable
- [ ] CAT 12 (compliance)
- [ ] CAT 15 (API)

---
_Assigned by **tajccil** per Phase 2 plan. Source: `talo/epics-and-stories.csv`._

---

## Definition of Done (local workflow)

- [ ] Implementation complete
- [ ] All acceptance criteria above verified
- [ ] Tests written and passing (all test cases green)
- [ ] Committed on branch `feature/E2-onboarding-and-household-profile` and pushed to GitLab
- [ ] Ticket [#21](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/21) status updated

