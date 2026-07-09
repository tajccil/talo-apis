# US-E2-API-2 · Locale country and postcode on profile

> **Epic:** [E2 — Onboarding and Household Profile](E2-00-epic-onboarding-and-household-profile.md) · Priority **P0** · Due **2026-07-18**  
> **Milestone:** Phase 2 — W2 Profile + Microsoft · GitLab [#20](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/20)  
> **Branch:** `feature/E2-onboarding-and-household-profile`  
> **Status:** ⬜ Todo

#### User story
**AS A** global user
**I WANT** country locale postcode stored
**SO THAT** weather holidays formatting work

#### Acceptance criteria
- Given profile update when country_code and postcode set then persisted and returned
- Given an invalid ISO country_code (e.g. not a real 2-letter code) then 400, no partial save
- Given postcode format when validated then it is locale-aware (UK postcode format differs from other countries) — validate loosely per country rather than hardcoding a single regex

#### Context
Layers locale fields onto `US-E2-API-1`'s `Profile` model. Consumed downstream by `US-E3-API-2` (brief weather/travel needs a location), `US-E3-NAT-3` (GPS override falls back to postcode), and any future term-date/public-holiday logic that's country-specific.

#### Current codebase state
- Depends directly on `US-E2-API-1`'s `Profile` model existing. If not yet merged, coordinate rather than duplicating the model definition.
- No locale/geocoding library currently in `requirements.txt`.

#### Scope
- In scope: add `country_code` (ISO 3166-1 alpha-2), `postcode`, `locale` (e.g. `en-GB`) fields to `Profile`, validate on `PUT /api/profile`.
- Out of scope: geocoding postcode → lat/lng (that's for `US-E3-API-2`'s weather/travel integration to handle, this story just stores the raw string), full postcode regex validation per every country (loose validation — non-empty, reasonable length — is sufficient for pilot).

#### Technical approach
- `backend/app/models/profile.py::Profile`: add `country_code` (`StringField`, default `"GB"` given the initial Edinburgh-area target market), `postcode` (`StringField`, optional), `locale` (`StringField`, default `"en-GB"`).
- `backend/app/api/profile.py::PUT /api/profile`: validate `country_code` against a small ISO alpha-2 allowlist or a simple regex (`^[A-Z]{2}$`) rather than pulling in a full country-data library for this.

#### Test plan
Extend `backend/tests/test_profile_api.py`:
- `test_put_profile_stores_country_locale_postcode`
- `test_put_profile_rejects_invalid_country_code`
- `test_put_profile_defaults_to_gb_when_unset`

#### Manual verification
```bash
curl -X PUT http://localhost:5000/api/profile -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"country_code":"GB","postcode":"EH1 1AA"}'
curl -X PUT http://localhost:5000/api/profile -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"country_code":"XX"}'  # Expect 400
```

#### Definition of done
- [ ] All acceptance criteria pass (automated tests green)
- [ ] `API_DOCUMENTATION.md` updated with new profile fields
- [ ] No P0/P1 bugs open
- [ ] MR targets `stage`, branch `feature/20-locale-country-postcode-profile`

#### Dependencies
- Depends on: US-E2-API-1 (Profile model)
- Blocks: US-E3-API-2 (brief weather/travel), talo-native#20 (country/locale selection UI)

#### Details
| Field | Value |
|-------|-------|
| Epic | E2 — Onboarding and Household Profile |
| Repo | talo-apis |
| Week | W2 |
| Deadline | 2026-07-18 |
| Dependencies | US-E2-API-1 |
| Deliverables | profiles country_code locale postcode fields |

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
- [ ] Committed on branch `feature/E2-onboarding-and-household-profile` and pushed to GitLab
- [ ] Ticket [#20](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/20) status updated

