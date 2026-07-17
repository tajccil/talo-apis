# US-E3-API-3 · Template personalised greeting

> **Ticket:** [E3-03](../epics/E3-03-template-personalised-greeting.md) · GitLab [#24](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/24)
> **Epic:** E3 — Daily Brief Home and Personalization · **Branch:** `feature/E3-daily-brief-home-and-personalization`
> **Completed:** 2026-07-17 · **Status:** ✅ Done

## The task / issue
Make the brief's `greeting` personal: time-of-day **plus the user's name and
today's real event count** ("Good morning, Alex! You have 3 events today."),
instead of the bare time-of-day stub that was there.

## What we found
- `brief_service.py::_greeting(local_now)` returned time-of-day only
  ("Good morning." / "afternoon" / "evening") — **no name, no event count**, which
  is the entire point of the ticket. No `templates.py`, no greeting tests.

## How we solved it
- **`app/brief/templates.py`** — new pure, I/O-free `build_greeting(display_name,
  event_count, now=None) -> str`: time-of-day period + optional name + count.
  Name-less when no name (never `"Hi None"`/`"undefined"`); "free day" phrasing at
  zero events (never `"0 events"`); singular/plural event(s). Plain f-strings, no
  templating dependency (matches house style).
- **`app/brief/brief_service.py`** — `_enrich` now calls
  `build_greeting(user.display_name, len(events), now=<local now>)` and removes the
  old `_greeting` stub. `display_name` is the interim name source until profiles
  are wired for the brief (US-E2-API-1 models now exist; a later tweak can prefer
  `profile.first_name`).

## Acceptance criteria — result
- [x] greeting includes name + real event context → `test_build_greeting_includes_name_and_count`, `test_daily_brief_greeting_includes_name_and_event_count`
- [x] no display name → generic fallback, never "Hi undefined"/empty → `test_build_greeting_no_name_falls_back`, `test_build_greeting_blank_name_treated_as_no_name`
- [x] zero events → still renders ("free day"), not empty/error → `test_build_greeting_zero_events`, `test_daily_brief_greeting_free_day_when_no_events`
- [x] time-of-day morning/afternoon/evening → `test_build_greeting_time_of_day` (parametrized)

## Tests
`backend/tests/test_brief_greeting.py` (7) + 2 endpoint tests in
`test_brief_api.py`. Full suite: **899 passed**.

## Notes / follow-ups
- Greeting is set only for **today's** brief (past/future dates stay events-only),
  since time-of-day wording only makes sense for the live day — consistent with how
  weather/travel are gated.
