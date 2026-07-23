# Epics — CortexCraft / talo-project / talo-apis

> ✅ Populated 2026-07-07 from GitLab (@rizwanccil). Board: [talo-apis](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/boards).
> 🔄 Readiness synced 2026-07-23 to GitLab `status::*` (Ready for Testing / QA with Caveats / Gaps).
> Implementation still documented under [../solutions/](../solutions/README.md); badges below are **QA readiness**, not “Done”.

**Layout:** one file per ticket — 10 epic files + 26 story files = 36. Master flat list + milestone view: [../tickets.md](../tickets.md).

**Workflow:** one git branch per epic; complete each story, get all tests green, then commit & push on that epic's branch.


## E0 — Chat Assistant Core  ·  `feature/E0-chat-assistant-core` ✅ Ready for Testing
- ✅ **[Epic E0](E0-00-epic-chat-assistant-core.md)** · P0 · due 2026-08-15 · Ready for Testing
- ✅ [US-E0-API-1 Extend automation routing for weather maps calendar](E0-01-extend-automation-routing-for-weather-maps-calendar.md) · P0 · W1 · due 2026-07-11 · Ready for Testing
- ✅ [US-E0-API-2 Chat attachments endpoint for term-date uploads](E0-02-chat-attachments-endpoint-for-term-date-uploads.md) · P1 · W6 · due 2026-08-15 · Ready for Testing

## E1 — Auth and Calendar Foundation  ·  `feature/E1-auth-and-calendar-foundation` 🔶 Gaps
- 🔶 **[Epic E1](E1-00-epic-auth-and-calendar-foundation.md)** · P0 · due 2026-07-25 · Gaps
- ✅ [US-E1-API-1 Email password registration and login](E1-01-email-password-registration-and-login.md) · P0 · W1 · due 2026-07-11 · Ready for Testing
- ✅ [US-E1-API-2 Harden Google OAuth and mobile token exchange](E1-02-harden-google-oauth-and-mobile-token-exchange.md) · P0 · W1 · due 2026-07-11 · Ready for Testing
- 🟨 [US-E1-API-3 Microsoft OAuth and Graph calendar read](E1-03-microsoft-oauth-and-graph-calendar-read.md) · P0 · W2 · due 2026-07-18 · QA with Caveats
- 🟨 [US-E1-API-4 Apple Sign-In token exchange](E1-04-apple-sign-in-token-exchange.md) · P0 · W3 · due 2026-07-25 · QA with Caveats
- ✅ [US-E1-API-5 Calendar aggregator and unified events API](E1-05-calendar-aggregator-and-unified-events-api.md) · P0 · W3 · due 2026-07-25 · Ready for Testing
- ✅ [US-E1-API-6 iOS EventKit sync endpoint](E1-06-ios-eventkit-sync-endpoint.md) · P0 · W3 · due 2026-07-25 · Ready for Testing

## E2 — Onboarding and Household Profile  ·  `feature/E2-onboarding-and-household-profile` 🔶 Gaps
- 🔶 **[Epic E2](E2-00-epic-onboarding-and-household-profile.md)** · P0 · due 2026-08-22 · Gaps
- 🔶 [US-E2-API-1 Profiles and family_members MongoDB models](E2-01-profiles-and-family-members-mongodb-models.md) · P0 · W2 · due 2026-07-18 · Gaps
- ✅ [US-E2-API-2 Locale country and postcode on profile](E2-02-locale-country-and-postcode-on-profile.md) · P0 · W2 · due 2026-07-18 · Ready for Testing
- 🔶 [US-E2-API-3 Account and profile erasure endpoint](E2-03-account-and-profile-erasure-endpoint.md) · P2 · W7 · due 2026-08-22 · Gaps

## E3 — Daily Brief Home and Personalization  ·  `feature/E3-daily-brief-home-and-personalization` 🟨 QA with Caveats
- 🟨 **[Epic E3](E3-00-epic-daily-brief-home-and-personalization.md)** · P0 · due 2026-08-01 · QA with Caveats
- ✅ [US-E3-API-1 Brief service events-only MVP](E3-01-brief-service-events-only-mvp.md) · P0 · W1 · due 2026-07-11 · Ready for Testing
- 🟨 [US-E3-API-2 Brief weather and travel integration](E3-02-brief-weather-and-travel-integration.md) · P0 · W4 · due 2026-08-01 · QA with Caveats
- 🔶 [US-E3-API-3 Template personalised greeting](E3-03-template-personalised-greeting.md) · P1 · W3 · due 2026-07-25 · Gaps

## E4 — Generic Suggestion Engine  ·  `feature/E4-generic-suggestion-engine` 🔶 Gaps
_Implemented & merged into `1-epic-e0-chat-assistant-core` (2026-07-20); see the solution docs._

- 🔶 **[Epic E4](E4-00-epic-generic-suggestion-engine.md)** · P1 · due 2026-08-08 · Gaps
- ✅ [US-E4-API-1 Suggestions model and lifecycle API](E4-01-suggestions-model-and-lifecycle-api.md) · P0 · W5 · due 2026-08-08 · Ready for Testing
- ✅ [US-E4-API-2 Suggestion engine and rule plugin framework](E4-02-suggestion-engine-and-rule-plugin-framework.md) · P0 · W5 · due 2026-08-08 · Ready for Testing
- 🔶 [US-E4-API-3 August live rule plugins calendar travel weather gift tasks meet gmail](E4-03-august-live-rule-plugins-calendar-travel-weather-gift-tasks-meet-gmail.md) · P1 · W5 · due 2026-08-08 · Gaps
- 🟨 [US-E4-API-4 Suggestion AI ranking and copy personalisation](E4-04-suggestion-ai-ranking-and-copy-personalisation.md) · P1 · W5 · due 2026-08-08 · QA with Caveats
- ✅ [US-E4-API-5 Post-August plugin stubs Chat Groups News Keep Travel](E4-05-post-august-plugin-stubs-chat-groups-news-keep-travel.md) · P2 · W5 · due 2026-08-08 · Ready for Testing

## E5 — Trust and Activity Log  ·  `feature/E5-trust-and-activity-log` 🟨 QA with Caveats
_Implemented & merged into `1-epic-e0-chat-assistant-core` (2026-07-20); see the solution docs._

- 🟨 **[Epic E5](E5-00-epic-trust-and-activity-log.md)** · P1 · due 2026-08-08 · QA with Caveats
- 🟨 [US-E5-API-1 Product activity log API](E5-01-product-activity-log-api.md) · P1 · W5 · due 2026-08-08 · QA with Caveats

## E6 — Voice STT and TTS  ·  `feature/E6-voice-stt-and-tts` 🟨 QA with Caveats
_Implemented & merged into `1-epic-e0-chat-assistant-core` (2026-07-20); see the solution docs._

- 🟨 **[Epic E6](E6-00-epic-voice-stt-and-tts.md)** · P1 · due 2026-08-15 · QA with Caveats
- 🟨 [US-E6-API-1 Google STT and TTS endpoints](E6-01-google-stt-and-tts-endpoints.md) · P1 · W6 · due 2026-08-15 · QA with Caveats

## E7 — Notifications and Paywall  ·  `feature/E7-notifications-and-paywall` 🟨 QA with Caveats
_Implemented & merged into `1-epic-e0-chat-assistant-core` (2026-07-20); see the solution docs._

- 🟨 **[Epic E7](E7-00-epic-notifications-and-paywall.md)** · P1 · due 2026-08-22 · QA with Caveats
- 🟨 [US-E7-API-1 Hybrid push service and device registry](E7-01-hybrid-push-service-and-device-registry.md) · P1 · W6 · due 2026-08-15 · QA with Caveats
- 🟨 [US-E7-API-2 Stripe billing and day-7 paywall flags](E7-02-stripe-billing-and-day-7-paywall-flags.md) · P2 · W7 · due 2026-08-22 · QA with Caveats

## E8 — School Term Dates via Chat  ·  `feature/E8-school-term-dates-via-chat` 🟨 QA with Caveats
_Implemented & merged into `1-epic-e0-chat-assistant-core` (2026-07-20); see the solution docs._

- 🟨 **[Epic E8](E8-00-epic-school-term-dates-via-chat.md)** · P2 · due 2026-08-22 · QA with Caveats
- 🟨 [US-E8-API-1 Term date extraction and confirm flow](E8-01-term-date-extraction-and-confirm-flow.md) · P1 · W6 · due 2026-08-15 · QA with Caveats
- ✅ [US-E8-API-2 Term reminders in brief and suggestion rules](E8-02-term-reminders-in-brief-and-suggestion-rules.md) · P2 · W7 · due 2026-08-22 · Ready for Testing

## E9 — UAT and Release  ·  `feature/E9-uat-and-release` 🔶 Gaps
- 🔶 **[Epic E9](E9-00-epic-uat-and-release.md)** · P0 · due 2026-08-29 · Gaps
- 🔶 [US-E9-API-1 Deploy to Lucy hosting and bugfix support](E9-01-deploy-to-lucy-hosting-and-bugfix-support.md) · P0 · W8 · due 2026-08-29 · Gaps — a real production deployment exists (`docker-compose.prod.yml`, `Caddyfile`, `docs/APACHE_PRODUCTION_VHOST.md`, `docs/EDGE_PROXY.md`) with at least one diagnosed-and-fixed production bug on record.
