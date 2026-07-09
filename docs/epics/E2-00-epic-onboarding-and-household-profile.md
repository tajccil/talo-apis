# E2 — Onboarding and Household Profile  ·  Epic

> **Epic** · Priority **P0** · Due **2026-08-22** · GitLab [#3](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/3)  
> **Branch for this epic:** `feature/E2-onboarding-and-household-profile`  
> **Stories:** 3 · **Status:** ⬜ Todo

## Stories in this epic

| Order | Ticket | Priority | Due | Week | Status | File |
|-------|--------|----------|-----|------|--------|------|
| 1 | **US-E2-API-1** Profiles and family_members MongoDB models [#19](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/19) | P0 | 2026-07-18 | W2 | ⬜ | [E2-01-profiles-and-family-members-mongodb-models.md](E2-01-profiles-and-family-members-mongodb-models.md) |
| 2 | **US-E2-API-2** Locale country and postcode on profile [#20](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/20) | P0 | 2026-07-18 | W2 | ⬜ | [E2-02-locale-country-and-postcode-on-profile.md](E2-02-locale-country-and-postcode-on-profile.md) |
| 3 | **US-E2-API-3** Account and profile erasure endpoint [#21](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/21) | P2 | 2026-08-22 | W7 | ⬜ | [E2-03-account-and-profile-erasure-endpoint.md](E2-03-account-and-profile-erasure-endpoint.md) |

---

## Epic: Onboarding and Household Profile

Captures the household context (parent, partner, children with ages/schools, locale/postcode) that every downstream feature personalises against — the Daily Brief greeting (E3), gift-reminder suggestions (E4), and term-date extraction (E8) all read this data. Includes a GDPR-driven erasure endpoint since children's data triggers ICO Children's Code compliance from day one. Priority: P0 (MVP).

## Child stories (talo-apis)
| # | Title | Priority | Week |
|---|---|---|---|
| #19 | [US-E2-API-1] Profiles and family_members MongoDB models | P0 | W2 |
| #20 | [US-E2-API-2] Locale country and postcode on profile | P0 | W2 |
| #21 | [US-E2-API-3] Account and profile erasure endpoint | P2 | W7 |

See also talo-native#3 for the native-side stories in this epic.

## Epic Definition of Done
- [ ] US-E2-API-1 and US-E2-API-2 acceptance criteria pass (P0, W2 gate)
- [ ] US-E2-API-3 acceptance criteria pass, CAT 12 compliance reviewed (P2, W7 gate)
- [ ] `API_DOCUMENTATION.md` updated for all new endpoints
- [ ] No P0/P1 bugs open across child stories

