# Solutions log

One markdown file **per completed ticket**, written when the ticket is done.
Each captures **what the task/issue was** and **how we solved it** — so the
work is documented after every completion (per the agreed process).

- **File name:** same code as the ticket, e.g. `E0-01-extend-automation-routing.md`
- **When:** create/finalize it right after a ticket's tests are green and it's pushed.
- **Template:** copy `_TEMPLATE.md`.

| Ticket | Solution doc | Status |
|--------|--------------|--------|
| E0-01 · Extend automation routing (weather/maps/calendar) | [E0-01-extend-automation-routing.md](E0-01-extend-automation-routing.md) | Ready for Testing |
| E0-02 · Chat attachments endpoint (term-date uploads) | [E0-02-chat-attachments-endpoint.md](E0-02-chat-attachments-endpoint.md) | Ready for Testing |
| E1-01 · Email password registration and login | [E1-01-email-password-registration-and-login.md](E1-01-email-password-registration-and-login.md) | Ready for Testing |
| E1-02 · Harden Google OAuth and mobile token exchange | [E1-02-harden-google-oauth-and-mobile-token-exchange.md](E1-02-harden-google-oauth-and-mobile-token-exchange.md) | Ready for Testing |
| E1-03 · Microsoft OAuth and Graph calendar read | [E1-03-microsoft-oauth-and-graph-calendar-read.md](E1-03-microsoft-oauth-and-graph-calendar-read.md) | QA with Caveats |
| E1-04 · Apple Sign-In token exchange | [E1-04-apple-sign-in-token-exchange.md](E1-04-apple-sign-in-token-exchange.md) | QA with Caveats |
| E1-05 · Calendar aggregator and unified events API | [E1-05-calendar-aggregator-and-unified-events-api.md](E1-05-calendar-aggregator-and-unified-events-api.md) | Ready for Testing |
| E1-06 · iOS EventKit sync endpoint | [E1-06-ios-eventkit-sync-endpoint.md](E1-06-ios-eventkit-sync-endpoint.md) | Ready for Testing |
| E2-01 · Profiles and family_members MongoDB models | [E2-01-profiles-and-family-members-mongodb-models.md](E2-01-profiles-and-family-members-mongodb-models.md) | Gaps |
| E2-02 · Locale country and postcode on profile | [E2-02-locale-country-and-postcode-on-profile.md](E2-02-locale-country-and-postcode-on-profile.md) | Ready for Testing |
| E2-03 · Account and profile erasure endpoint | [E2-03-account-and-profile-erasure-endpoint.md](E2-03-account-and-profile-erasure-endpoint.md) | Gaps |
| E3-01 · Brief service events-only MVP | [E3-01-brief-service-events-only-mvp.md](E3-01-brief-service-events-only-mvp.md) | Ready for Testing |
| E3-02 · Brief weather and travel integration | [E3-02-brief-weather-and-travel-integration.md](E3-02-brief-weather-and-travel-integration.md) | QA with Caveats |
| E3-03 · Template personalised greeting | [E3-03-template-personalised-greeting.md](E3-03-template-personalised-greeting.md) | Gaps |
| E4-01 · Suggestions model and lifecycle API | [E4-01-suggestions-model-and-lifecycle-api.md](E4-01-suggestions-model-and-lifecycle-api.md) | Ready for Testing |
| E4-02 · Suggestion engine and rule plugin framework | [E4-02-suggestion-engine-and-rule-plugin-framework.md](E4-02-suggestion-engine-and-rule-plugin-framework.md) | Ready for Testing |
| E4-03 · August live rule plugins (calendar/travel/weather/gift/tasks/meet/gmail) | [E4-03-august-live-rule-plugins-calendar-travel-weather-gift-tasks-meet-gmail.md](E4-03-august-live-rule-plugins-calendar-travel-weather-gift-tasks-meet-gmail.md) | Gaps |
| E4-04 · Suggestion AI ranking and copy personalisation | [E4-04-suggestion-ai-ranking-and-copy-personalisation.md](E4-04-suggestion-ai-ranking-and-copy-personalisation.md) | QA with Caveats |
| E4-05 · Post-August plugin stubs (chat/groups/news/keep/travel) | [E4-05-post-august-plugin-stubs-chat-groups-news-keep-travel.md](E4-05-post-august-plugin-stubs-chat-groups-news-keep-travel.md) | Ready for Testing |
| E5-01 · Product activity log API | [E5-01-product-activity-log-api.md](E5-01-product-activity-log-api.md) | QA with Caveats |
| E6-01 · Google STT and TTS endpoints | [E6-01-google-stt-and-tts-endpoints.md](E6-01-google-stt-and-tts-endpoints.md) | QA with Caveats |
| E7-01 · Hybrid push service and device registry | [E7-01-hybrid-push-service-and-device-registry.md](E7-01-hybrid-push-service-and-device-registry.md) | QA with Caveats |
| E7-02 · Stripe billing and day-7 paywall flags | [E7-02-stripe-billing-and-day-7-paywall-flags.md](E7-02-stripe-billing-and-day-7-paywall-flags.md) | QA with Caveats |
| E8-01 · Term date extraction and confirm flow | [E8-01-term-date-extraction-and-confirm-flow.md](E8-01-term-date-extraction-and-confirm-flow.md) | QA with Caveats |
| E8-02 · Term reminders in brief and suggestion rules | [E8-02-term-reminders-in-brief-and-suggestion-rules.md](E8-02-term-reminders-in-brief-and-suggestion-rules.md) | Ready for Testing |
| E9-01 · Deploy to Lucy hosting and bugfix support | [E9-01-deploy-to-lucy-hosting-and-bugfix-support.md](E9-01-deploy-to-lucy-hosting-and-bugfix-support.md) | Gaps |

Solution docs above document implementation on `1-epic-e0-chat-assistant-core`.
**Status** column = GitLab readiness 2026-07-23 (Ready for Testing / QA with Caveats / Gaps),
not “code missing”. See [../epics/index.md](../epics/index.md) and workspace
`project-documentation/epic-readiness-and-dod.md`.
