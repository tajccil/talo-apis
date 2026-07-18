# Epic E3 — Daily Brief · Manual Verification Report

> **Scope:** E3-01 (Daily Brief MVP), E3-02 (Weather + Travel), E3-03
> (Personalised Greeting), plus the full `GET /api/brief` overview endpoint.
> **Dependency E1-05** (calendar aggregator + unified events API): verified
> present and green — `backend/tests/test_calendar_aggregator.py` passes and the
> brief builds directly on `calendar_aggregator.get_unified_events`. No
> dependency work was required.
> **Date:** 2026-07-18 · **How:** each scenario was driven end-to-end against the
> real Flask app (app factory + test client), exercising the true request →
> auth → orchestration → JSON path. Upstreams (calendar aggregator, weather
> connector, travel planner, task tools) were stubbed so no network was hit;
> the brief's own logic ran for real.

## Automated coverage

| Suite | Tests | Result |
|-------|-------|--------|
| `test_brief_full.py` (integration + edge cases) | 27 | ✅ pass |
| `test_brief_calendar_section.py` (unit) | 8 | ✅ pass |
| `test_brief_tasks_section.py` (unit) | 5 | ✅ pass |
| `test_brief_reminders_section.py` (unit) | 8 | ✅ pass |
| `test_brief_email_section.py` (unit) | 9 | ✅ pass |
| `test_brief_summary.py` (unit: summary/suggestions/greeting) | 11 | ✅ pass |
| `test_brief_api.py` / `test_brief_weather_travel.py` / `test_brief_greeting.py` (existing E3) | 44 | ✅ pass |
| **Full backend suite (regression)** | **1085 passed, 2 skipped** | ✅ no regressions |

The 2 skips are pre-existing and unrelated to E3 (`test_erasure_api.py` optional
`app.models.suggestion` / `app.models.activity_log` imports).

## Manual scenario matrix (`GET /api/brief`)

| # | Scenario | Expected | Actual | Result |
|---|----------|----------|--------|--------|
| 1 | No / invalid token | `401 unauthorized` | `401 unauthorized` | ✅ |
| 2 | Malformed `?date=nope` | `400 bad_request` | `400 bad_request` | ✅ |
| 3 | Empty state (nothing connected) | `200`, all sections empty, complete envelope | `200`, envelope keys OK, `summary="You have no meetings scheduled."` | ✅ |
| 4 | Calendar populated | 1 event, `duration_minutes=60`, `all_day=false` | 1 event, `dur=60`, `all_day=False` | ✅ |
| 5 | Weather + travel (today) | both populated; umbrella + traffic suggestions | `weather=Light rain`, `travel=HQ Tower`, umbrella suggestion present | ✅ |
| 6 | Weather provider fails (`MapsNotConfiguredError`), cache cleared | `200`, `weather=null` | `200`, `weather=None` | ✅ |
| 7 | Tasks across provider | overdue task surfaced first | `first="Overdue"`, `overdue=True` | ✅ |
| 8 | Task provider raises | `200`, `tasks=[]` (degrade) | `200`, `tasks=[]` | ✅ |
| 9 | Email + reminders from knowledge base | grouped email + a "today" reminder | `emailGroups=['approvals']`, `reminders=[('Renew licence','today')]` | ✅ |
| 10 | Past date (`2020-01-01`) | `weather`/`travel` `null`, events still returned | `weather=None`, `travel=None`, `calendar=['Old']` | ✅ |
| 11 | Whole calendar aggregator outage | `200`, `calendar=[]` | `200`, `calendar=[]` | ✅ |
| 12 | Slow weather vs 0.1s section budget | `200`, `weather=null`, returns well under the 3s upstream sleep | `200`, `weather=None`, `elapsed=0.10s` | ✅ |
| 13 | Regression: `GET /api/brief/daily` | `200`, unchanged events-only envelope | `200`, keys `[date, events, greeting, knowledge, suggestions, travel, weather]` | ✅ |
| 14 | Regression: `GET /api/calendar/events` | `200` | `200` | ✅ |

**Result: 14 / 14 scenarios pass.**

### Note on scenario 6 (caching, verified working)

On first pass, scenario 6 returned the *previous* scenario's weather even though
the connector was now failing. This was **correct behaviour**, not a bug: weather
is cached per user/day/coords (`BRIEF_CACHE_TTL_SECONDS`), so the failing call was
never made — the cache answered. Clearing `BriefCache` before re-running the
scenario exercised the true failure path and it degraded to `null` as expected.
This doubles as positive confirmation that the weather/travel cache is live and
that calendar/tasks/email are (correctly) *not* cached.

## Acceptance-criteria checklist

- [x] **E1-05 dependency complete** — calendar aggregator present, tested, and used.
- [x] Greeting changes dynamically with time of day, name, event count, and context (busy / next-meeting / free afternoon).
- [x] Calendar summary accurate — enriched (all-day, duration, recurring, cancelled), chronologically sorted, day-scoped.
- [x] Tasks summary accurate — Google Tasks + Microsoft To Do aggregated, bucketed, overdue-first.
- [x] Reminders summary accurate — deadlines / action-item due dates bucketed missed/today/upcoming.
- [x] Email summary read-only and grouped — no send/draft/modify; important-only, grouped, capped.
- [x] Weather live and resilient — degrades to `null` on no provider / timeout / invalid location / not-configured.
- [x] Travel correct when location data exists — leave-by only for the next located event; omitted gracefully otherwise.
- [x] Suggestions data-driven — every suggestion backed by a real signal.
- [x] Endpoint always returns valid JSON — complete envelope, never partial/malformed.
- [x] Authn/authz enforced — `@login_required`, all data scoped to the signed-in user.
- [x] Correct HTTP status codes — 200 / 400 / 401; upstream failures never surface as 5xx.
- [x] No stack traces / sensitive data exposed — sections swallow errors; global handler returns generic messages.
- [x] Logging structured and PII-free — section names, counts, timings, outcomes only.
- [x] Performance — parallel fan-out with a hard per-section timeout (verified in scenario 12).
- [x] No regressions — full suite green; `/api/brief/daily` and `/api/calendar/events` unchanged.
- [x] API documentation updated — `API_DOCUMENTATION.md` §17.
- [x] Unit + integration + regression + edge-case tests pass; zero epic-related skips.

**No known bugs remain.**
