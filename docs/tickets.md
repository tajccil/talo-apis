# Talo APIs — Tickets (Phase 2)

Master index from GitLab [`CortexCraft/talo-project/talo-apis`](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/boards) on **2026-07-07**. **36 tickets** — 10 epics, 26 user stories.

> 🔄 Readiness synced 2026-07-23 from GitLab `status::*` labels (see workspace
> `project-documentation/gitlab-readiness-update-log.md` + `epic-readiness-and-dod.md`).
> Code exists for E0–E8 on `1-epic-e0-chat-assistant-core`; status below is **QA readiness**,
> not “not started”. **E0 Ready for Testing**; **E3/E5–E8 QA with Caveats**; **E1/E2/E4/E9 Gaps**.

**Layout:** one file per ticket in [epics/](epics/) (`E<n>-00-epic-*.md` + `E<n>-<nn>-*.md`).

## Working process

1. Create one branch **per epic**: `feature/E<n>-<slug>` (branch name is in each epic file).
2. Work its stories one at a time; implement + get **all test cases green**.
3. Commit & push on that epic's branch, then move to the next story.
4. Tick the boxes here and in the ticket file as you go.


## Epics

| Epic | Title | Priority | Due | Stories | Branch | File |
|------|-------|----------|-----|---------|--------|------|
| **E0** | Chat Assistant Core | P0 | 2026-08-15 | 2 | `feature/E0-chat-assistant-core` | [epics/E0-00-epic-chat-assistant-core.md](epics/E0-00-epic-chat-assistant-core.md) |
| **E1** | Auth and Calendar Foundation | P0 | 2026-07-25 | 6 | `feature/E1-auth-and-calendar-foundation` | [epics/E1-00-epic-auth-and-calendar-foundation.md](epics/E1-00-epic-auth-and-calendar-foundation.md) |
| **E2** | Onboarding and Household Profile | P0 | 2026-08-22 | 3 | `feature/E2-onboarding-and-household-profile` | [epics/E2-00-epic-onboarding-and-household-profile.md](epics/E2-00-epic-onboarding-and-household-profile.md) |
| **E3** | Daily Brief Home and Personalization | P0 | 2026-08-01 | 3 | `feature/E3-daily-brief-home-and-personalization` | [epics/E3-00-epic-daily-brief-home-and-personalization.md](epics/E3-00-epic-daily-brief-home-and-personalization.md) |
| **E4** | Generic Suggestion Engine | P1 | 2026-08-08 | 5 | `feature/E4-generic-suggestion-engine` | [epics/E4-00-epic-generic-suggestion-engine.md](epics/E4-00-epic-generic-suggestion-engine.md) |
| **E5** | Trust and Activity Log | P1 | 2026-08-08 | 1 | `feature/E5-trust-and-activity-log` | [epics/E5-00-epic-trust-and-activity-log.md](epics/E5-00-epic-trust-and-activity-log.md) |
| **E6** | Voice STT and TTS | P1 | 2026-08-15 | 1 | `feature/E6-voice-stt-and-tts` | [epics/E6-00-epic-voice-stt-and-tts.md](epics/E6-00-epic-voice-stt-and-tts.md) |
| **E7** | Notifications and Paywall | P1 | 2026-08-22 | 2 | `feature/E7-notifications-and-paywall` | [epics/E7-00-epic-notifications-and-paywall.md](epics/E7-00-epic-notifications-and-paywall.md) |
| **E8** | School Term Dates via Chat | P2 | 2026-08-22 | 2 | `feature/E8-school-term-dates-via-chat` | [epics/E8-00-epic-school-term-dates-via-chat.md](epics/E8-00-epic-school-term-dates-via-chat.md) |
| **E9** | UAT and Release | P0 | 2026-08-29 | 1 | `feature/E9-uat-and-release` | [epics/E9-00-epic-uat-and-release.md](epics/E9-00-epic-uat-and-release.md) |

## All tickets by epic


### E0 — Chat Assistant Core  ·  `feature/E0-chat-assistant-core`

- ✅ **[Epic E0](epics/E0-00-epic-chat-assistant-core.md)** [#1](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/1) · P0 · due 2026-08-15 · Ready for Testing
- ✅ [US-E0-API-1 Extend automation routing for weather maps calendar](epics/E0-01-extend-automation-routing-for-weather-maps-calendar.md) [#11](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/11) · P0 · W1 · due 2026-07-11 · Ready for Testing
- ✅ [US-E0-API-2 Chat attachments endpoint for term-date uploads](epics/E0-02-chat-attachments-endpoint-for-term-date-uploads.md) [#12](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/12) · P1 · W6 · due 2026-08-15 · Ready for Testing

### E1 — Auth and Calendar Foundation  ·  `feature/E1-auth-and-calendar-foundation`

- 🔶 **[Epic E1](epics/E1-00-epic-auth-and-calendar-foundation.md)** [#2](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/2) · P0 · due 2026-07-25 · Gaps
- ✅ [US-E1-API-1 Email password registration and login](epics/E1-01-email-password-registration-and-login.md) [#13](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/13) · P0 · W1 · due 2026-07-11 · Ready for Testing
- ✅ [US-E1-API-2 Harden Google OAuth and mobile token exchange](epics/E1-02-harden-google-oauth-and-mobile-token-exchange.md) [#14](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/14) · P0 · W1 · due 2026-07-11 · Ready for Testing
- 🟨 [US-E1-API-3 Microsoft OAuth and Graph calendar read](epics/E1-03-microsoft-oauth-and-graph-calendar-read.md) [#15](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/15) · P0 · W2 · due 2026-07-18 · QA with Caveats
- 🟨 [US-E1-API-4 Apple Sign-In token exchange](epics/E1-04-apple-sign-in-token-exchange.md) [#16](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/16) · P0 · W3 · due 2026-07-25 · QA with Caveats
- ✅ [US-E1-API-5 Calendar aggregator and unified events API](epics/E1-05-calendar-aggregator-and-unified-events-api.md) [#17](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/17) · P0 · W3 · due 2026-07-25 · Ready for Testing
- ✅ [US-E1-API-6 iOS EventKit sync endpoint](epics/E1-06-ios-eventkit-sync-endpoint.md) [#18](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/18) · P0 · W3 · due 2026-07-25 · Ready for Testing

### E2 — Onboarding and Household Profile  ·  `feature/E2-onboarding-and-household-profile`

- 🔶 **[Epic E2](epics/E2-00-epic-onboarding-and-household-profile.md)** [#3](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/3) · P0 · due 2026-08-22 · Gaps
- 🔶 [US-E2-API-1 Profiles and family_members MongoDB models](epics/E2-01-profiles-and-family-members-mongodb-models.md) [#19](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/19) · P0 · W2 · due 2026-07-18 · Gaps
- ✅ [US-E2-API-2 Locale country and postcode on profile](epics/E2-02-locale-country-and-postcode-on-profile.md) [#20](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/20) · P0 · W2 · due 2026-07-18 · Ready for Testing
- 🔶 [US-E2-API-3 Account and profile erasure endpoint](epics/E2-03-account-and-profile-erasure-endpoint.md) [#21](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/21) · P2 · W7 · due 2026-08-22 · Gaps

### E3 — Daily Brief Home and Personalization  ·  `feature/E3-daily-brief-home-and-personalization`

- 🟨 **[Epic E3](epics/E3-00-epic-daily-brief-home-and-personalization.md)** [#4](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/4) · P0 · due 2026-08-01 · QA with Caveats
- ✅ [US-E3-API-1 Brief service events-only MVP](epics/E3-01-brief-service-events-only-mvp.md) [#22](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/22) · P0 · W1 · due 2026-07-11 · Ready for Testing
- 🟨 [US-E3-API-2 Brief weather and travel integration](epics/E3-02-brief-weather-and-travel-integration.md) [#23](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/23) · P0 · W4 · due 2026-08-01 · QA with Caveats
- 🔶 [US-E3-API-3 Template personalised greeting](epics/E3-03-template-personalised-greeting.md) [#24](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/24) · P1 · W3 · due 2026-07-25 · Gaps

### E4 — Generic Suggestion Engine  ·  `feature/E4-generic-suggestion-engine`

- 🔶 **[Epic E4](epics/E4-00-epic-generic-suggestion-engine.md)** [#5](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/5) · P1 · due 2026-08-08 · Gaps
- ✅ [US-E4-API-1 Suggestions model and lifecycle API](epics/E4-01-suggestions-model-and-lifecycle-api.md) [#25](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/25) · P0 · W5 · due 2026-08-08 · Ready for Testing
- ✅ [US-E4-API-2 Suggestion engine and rule plugin framework](epics/E4-02-suggestion-engine-and-rule-plugin-framework.md) [#26](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/26) · P0 · W5 · due 2026-08-08 · Ready for Testing
- 🔶 [US-E4-API-3 August live rule plugins calendar travel weather gift tasks meet gmail](epics/E4-03-august-live-rule-plugins-calendar-travel-weather-gift-tasks-meet-gmail.md) [#27](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/27) · P1 · W5 · due 2026-08-08 · Gaps
- 🟨 [US-E4-API-4 Suggestion AI ranking and copy personalisation](epics/E4-04-suggestion-ai-ranking-and-copy-personalisation.md) [#28](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/28) · P1 · W5 · due 2026-08-08 · QA with Caveats
- ✅ [US-E4-API-5 Post-August plugin stubs Chat Groups News Keep Travel](epics/E4-05-post-august-plugin-stubs-chat-groups-news-keep-travel.md) [#29](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/29) · P2 · W5 · due 2026-08-08 · Ready for Testing

### E5 — Trust and Activity Log  ·  `feature/E5-trust-and-activity-log`

- 🟨 **[Epic E5](epics/E5-00-epic-trust-and-activity-log.md)** [#6](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/6) · P1 · due 2026-08-08 · QA with Caveats
- 🟨 [US-E5-API-1 Product activity log API](epics/E5-01-product-activity-log-api.md) [#30](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/30) · P1 · W5 · due 2026-08-08 · QA with Caveats

### E6 — Voice STT and TTS  ·  `feature/E6-voice-stt-and-tts`

- 🟨 **[Epic E6](epics/E6-00-epic-voice-stt-and-tts.md)** [#7](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/7) · P1 · due 2026-08-15 · QA with Caveats
- 🟨 [US-E6-API-1 Google STT and TTS endpoints](epics/E6-01-google-stt-and-tts-endpoints.md) [#31](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/31) · P1 · W6 · due 2026-08-15 · QA with Caveats

### E7 — Notifications and Paywall  ·  `feature/E7-notifications-and-paywall`

- 🟨 **[Epic E7](epics/E7-00-epic-notifications-and-paywall.md)** [#8](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/8) · P1 · due 2026-08-22 · QA with Caveats
- 🟨 [US-E7-API-1 Hybrid push service and device registry](epics/E7-01-hybrid-push-service-and-device-registry.md) [#32](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/32) · P1 · W6 · due 2026-08-15 · QA with Caveats
- 🟨 [US-E7-API-2 Stripe billing and day-7 paywall flags](epics/E7-02-stripe-billing-and-day-7-paywall-flags.md) [#33](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/33) · P2 · W7 · due 2026-08-22 · QA with Caveats

### E8 — School Term Dates via Chat  ·  `feature/E8-school-term-dates-via-chat`

- 🟨 **[Epic E8](epics/E8-00-epic-school-term-dates-via-chat.md)** [#9](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/9) · P2 · due 2026-08-22 · QA with Caveats
- 🟨 [US-E8-API-1 Term date extraction and confirm flow](epics/E8-01-term-date-extraction-and-confirm-flow.md) [#34](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/34) · P1 · W6 · due 2026-08-15 · QA with Caveats
- ✅ [US-E8-API-2 Term reminders in brief and suggestion rules](epics/E8-02-term-reminders-in-brief-and-suggestion-rules.md) [#35](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/35) · P2 · W7 · due 2026-08-22 · Ready for Testing

### E9 — UAT and Release  ·  `feature/E9-uat-and-release`

- 🔶 **[Epic E9](epics/E9-00-epic-uat-and-release.md)** [#10](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/10) · P0 · due 2026-08-29 · Gaps
- 🔶 [US-E9-API-1 Deploy to Lucy hosting and bugfix support](epics/E9-01-deploy-to-lucy-hosting-and-bugfix-support.md) [#36](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/36) · P0 · W8 · due 2026-08-29 · Gaps

## By milestone (delivery weeks)


### Phase 2 — W1 Foundation  (4 stories)

- ✅ [US-E0-API-1 Extend automation routing for weather maps calendar](epics/E0-01-extend-automation-routing-for-weather-maps-calendar.md) · P0 · Ready for Testing
- ✅ [US-E1-API-1 Email password registration and login](epics/E1-01-email-password-registration-and-login.md) · P0 · Ready for Testing
- ✅ [US-E1-API-2 Harden Google OAuth and mobile token exchange](epics/E1-02-harden-google-oauth-and-mobile-token-exchange.md) · P0 · Ready for Testing
- ✅ [US-E3-API-1 Brief service events-only MVP](epics/E3-01-brief-service-events-only-mvp.md) · P0 · Ready for Testing

### Phase 2 — W2 Profile + Microsoft  (3 stories)

- 🟨 [US-E1-API-3 Microsoft OAuth and Graph calendar read](epics/E1-03-microsoft-oauth-and-graph-calendar-read.md) · P0 · QA with Caveats
- 🔶 [US-E2-API-1 Profiles and family_members MongoDB models](epics/E2-01-profiles-and-family-members-mongodb-models.md) · P0 · Gaps
- ✅ [US-E2-API-2 Locale country and postcode on profile](epics/E2-02-locale-country-and-postcode-on-profile.md) · P0 · Ready for Testing

### Phase 2 — W3 Apple + Brief v1  (4 stories)

- 🟨 [US-E1-API-4 Apple Sign-In token exchange](epics/E1-04-apple-sign-in-token-exchange.md) · P0 · QA with Caveats
- ✅ [US-E1-API-5 Calendar aggregator and unified events API](epics/E1-05-calendar-aggregator-and-unified-events-api.md) · P0 · Ready for Testing
- ✅ [US-E1-API-6 iOS EventKit sync endpoint](epics/E1-06-ios-eventkit-sync-endpoint.md) · P0 · Ready for Testing
- 🔶 [US-E3-API-3 Template personalised greeting](epics/E3-03-template-personalised-greeting.md) · P1 · Gaps

### Phase 2 — W4 Weather + Travel  (1 stories)

- 🟨 [US-E3-API-2 Brief weather and travel integration](epics/E3-02-brief-weather-and-travel-integration.md) · P0 · QA with Caveats

### Phase 2 — W5 Suggestion Engine  (6 stories)

- ✅ [US-E4-API-1 Suggestions model and lifecycle API](epics/E4-01-suggestions-model-and-lifecycle-api.md) · P0 · Ready for Testing
- ✅ [US-E4-API-2 Suggestion engine and rule plugin framework](epics/E4-02-suggestion-engine-and-rule-plugin-framework.md) · P0 · Ready for Testing
- 🔶 [US-E4-API-3 August live rule plugins calendar travel weather gift tasks meet gmail](epics/E4-03-august-live-rule-plugins-calendar-travel-weather-gift-tasks-meet-gmail.md) · P1 · Gaps
- 🟨 [US-E4-API-4 Suggestion AI ranking and copy personalisation](epics/E4-04-suggestion-ai-ranking-and-copy-personalisation.md) · P1 · QA with Caveats
- ✅ [US-E4-API-5 Post-August plugin stubs Chat Groups News Keep Travel](epics/E4-05-post-august-plugin-stubs-chat-groups-news-keep-travel.md) · P2 · Ready for Testing
- 🟨 [US-E5-API-1 Product activity log API](epics/E5-01-product-activity-log-api.md) · P1 · QA with Caveats

### Phase 2 — W6 Push + Voice + Terms  (4 stories)

- ✅ [US-E0-API-2 Chat attachments endpoint for term-date uploads](epics/E0-02-chat-attachments-endpoint-for-term-date-uploads.md) · P1 · Ready for Testing
- 🟨 [US-E6-API-1 Google STT and TTS endpoints](epics/E6-01-google-stt-and-tts-endpoints.md) · P1 · QA with Caveats
- 🟨 [US-E7-API-1 Hybrid push service and device registry](epics/E7-01-hybrid-push-service-and-device-registry.md) · P1 · QA with Caveats
- 🟨 [US-E8-API-1 Term date extraction and confirm flow](epics/E8-01-term-date-extraction-and-confirm-flow.md) · P1 · QA with Caveats

### Phase 2 — W7 Paywall + Deploy  (3 stories)

- 🔶 [US-E2-API-3 Account and profile erasure endpoint](epics/E2-03-account-and-profile-erasure-endpoint.md) · P2 · Gaps
- 🟨 [US-E7-API-2 Stripe billing and day-7 paywall flags](epics/E7-02-stripe-billing-and-day-7-paywall-flags.md) · P2 · QA with Caveats
- ✅ [US-E8-API-2 Term reminders in brief and suggestion rules](epics/E8-02-term-reminders-in-brief-and-suggestion-rules.md) · P2 · Ready for Testing

### Phase 2 — W8 UAT  (1 stories)

- 🔶 [US-E9-API-1 Deploy to Lucy hosting and bugfix support](epics/E9-01-deploy-to-lucy-hosting-and-bugfix-support.md) · P0 · Gaps

---
**Status legend:** ✅ Ready for Testing · 🟨 QA with Caveats · 🔶 Gaps · ⛔ Blocked

