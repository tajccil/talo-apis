# Epic E3 — Daily Brief Home & Personalization

> **Priority** P0 · **Status** 🟡 In progress — US-E3-API-1 done; US-E3-API-2/-3 pending · Branch `feature/E3-daily-brief-home-and-personalization`
> Internal spec: `docs/epics/E3-00-epic-daily-brief-home-and-personalization.md` · GitLab [#4](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/4)

## Why this epic exists

The Daily Brief is TALO's home-screen centerpiece — one personalized view of today's events, weather, travel to the next location-based event, and a proactive suggestion. It's the reason a user opens the app each morning and the payoff for connecting a calendar in E1/E2. The epic is built **incrementally on one stable response envelope** so the native home screen never handles a breaking contract change mid-epic.

| Ticket | Title | Delivers | Doc |
|--------|-------|----------|-----|
| **US-E3-API-1** | Brief service — events-only MVP | `GET /api/brief/daily` (today's events; `weather`/`travel`/`greeting` null placeholders) | [E3-01-brief-service-events-only-mvp.md](E3-01-brief-service-events-only-mvp.md) |
| **US-E3-API-2** | Brief weather & travel integration | fills `weather` + `travel` (cached per user/day) | ⬜ pending |
| **US-E3-API-3** | Template personalised greeting | fills `greeting` | ⬜ pending |

## The stable envelope

Every story adds fields to this one response — never renames or removes:

```json
{ "date": "...", "events": [...], "weather": null, "travel": null, "greeting": null, "suggestions": [] }
```

`US-E3-API-1` ships `date` + `events`; the rest are present as `null`/`[]` so the client builds against the final shape today.

## Status & test coverage

- **US-E3-API-1:** ✅ Done — `app/brief/brief_service.py` + `app/api/brief.py`, 15 tests in `tests/test_brief_api.py`, full suite 403 green. Live-verified.
- **US-E3-API-2, -3:** not started.

Depends on **US-E1-API-5** (calendar aggregator) — shipped. Blocks native **US-E3-NAT-1** (`useDailyBrief`).
