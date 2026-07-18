# US-E2-API-2 · Locale, country and postcode on profile

> **Ticket:** [E2-02](../epics/E2-02-locale-country-and-postcode-on-profile.md) · GitLab [#20](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/20)
> **Epic:** E2 — Onboarding and Household Profile · **Branch:** `feature/E2-onboarding-and-household-profile`
> **Completed:** 2026-07-17 · **Status:** ✅ Done

## The task / issue
The household profile needs a country/locale/postcode so weather, travel
planning, and date formatting can be localized — with sane defaults so a user
who never sets them isn't broken.

## What we found
Landed in the same change as US-E2-API-1 (the `Profile` model didn't exist
before that, so there was nothing to add locale fields to yet).

## How we solved it
- **`app/models/profile.py`** — `country_code` (ISO 3166-1 alpha-2, default
  `GB`), `postcode`, `locale` (default `en-GB`).
- **`app/services/profile_service.py`** / **`app/api/profile.py`** — validates
  `country_code` against the ISO list (rejects garbage codes with a structured
  400), and applies **loose** postcode validation for non-UK countries (a
  strict UK-format check would reject every other country's real postcodes)
  while still catching obviously-implausible UK postcodes.

## Acceptance criteria — result
- [x] Country/postcode/locale stored on the profile → `test_stores_country_locale_postcode`
- [x] Invalid ISO country code rejected → `test_rejects_invalid_country_code`
- [x] Defaults to GB/en-GB when unset → `test_defaults_to_gb_when_unset`
- [x] Non-UK postcodes use loose validation (not rejected as "invalid UK") → `test_non_uk_postcode_uses_loose_validation`
- [x] Implausible UK postcode still rejected → `test_rejects_implausible_uk_postcode`

## Tests
`backend/tests/test_profile_api.py` — the locale/country/postcode tests above,
plus lowercase-normalization and locale-format checks, all passing.

## Notes / follow-ups
- None outstanding for this story.
