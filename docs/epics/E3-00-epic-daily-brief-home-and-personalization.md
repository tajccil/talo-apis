# E3 — Daily Brief Home and Personalization  ·  Epic

> **Epic** · Priority **P0** · Due **2026-08-01** · GitLab [#4](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/4)  
> **Branch for this epic:** `feature/E3-daily-brief-home-and-personalization`  
> **Stories:** 3 · **Status:** ⬜ Todo

## Stories in this epic

| Order | Ticket | Priority | Due | Week | Status | File |
|-------|--------|----------|-----|------|--------|------|
| 1 | **US-E3-API-1** Brief service events-only MVP [#22](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/22) | P0 | 2026-07-11 | W1 | ⬜ | [E3-01-brief-service-events-only-mvp.md](E3-01-brief-service-events-only-mvp.md) |
| 2 | **US-E3-API-2** Brief weather and travel integration [#23](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/23) | P0 | 2026-08-01 | W4 | ⬜ | [E3-02-brief-weather-and-travel-integration.md](E3-02-brief-weather-and-travel-integration.md) |
| 3 | **US-E3-API-3** Template personalised greeting [#24](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/24) | P1 | 2026-07-25 | W3 | ⬜ | [E3-03-template-personalised-greeting.md](E3-03-template-personalised-greeting.md) |

---

Epic parent for E3 — Daily Brief Home and Personalization.

## Why this epic exists

The Daily Brief is TALO's home-screen centerpiece and the reason a user opens the app each morning: a single, personalized view of today's events, weather, travel time to the next location-based event, and a proactive suggestion. Per the Executive Summary, TALO's unique value is "a chat-first experience with a Daily Brief home screen" for parents juggling fragmented calendars — the brief is the payoff for connecting a calendar during onboarding (Epic E1/E2). It's also in the MVP Phase 1 scope (P0) and directly gates the Success Metric "Daily Brief load: <3s P95 on 4G" and the NFR "Daily Brief API: <800ms P95 (cached weather/routes per user/day)". This epic builds the brief API incrementally — events-only MVP first (`US-E3-API-1`, already shipped), then weather/travel (`US-E3-API-2`), then a personalized greeting (`US-E3-API-3`) — using additive fields on one stable response envelope so the native home screen never has to handle a breaking contract change mid-epic.

## Child stories (talo-apis)

| IID | Title | Priority | Week |
|-----|-------|----------|------|
| #22 | [US-E3-API-1] Brief service events-only MVP | P0 | W1 |
| #23 | [US-E3-API-2] Brief weather and travel integration | P0 | W4 |
| #24 | [US-E3-API-3] Template personalised greeting | P1 | W3 |

See also talo-native#4 for the native-side stories in this epic.

## Epic-level definition of done

- [ ] `GET /api/brief/daily` returns the full envelope (`date`, `events`, `weather`, `travel`, `greeting`, `suggestions`) with all three API stories merged
- [ ] Brief API P95 latency <800ms with weather/routes cached per user/day (NFR)
- [ ] External API failures (weather/maps) degrade gracefully — brief still returns 200 with the affected field `null`, never a 5xx caused by a third-party outage
- [ ] `API_DOCUMENTATION.md` has a complete `GET /api/brief/daily` entry covering every field added across US-E3-API-1/2/3
- [ ] No P0/P1 bugs open across #22, #23, #24
- [ ] Native home screen (talo-native#4 epic) consumes the finished envelope with no further contract changes needed

