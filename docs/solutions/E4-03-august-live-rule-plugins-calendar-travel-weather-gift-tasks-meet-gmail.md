# US-E4-API-3 · August live rule plugins (calendar, travel, weather, gift, tasks, meet, gmail)

> **Ticket:** [E4-03](../epics/E4-03-august-live-rule-plugins-calendar-travel-weather-gift-tasks-meet-gmail.md) · GitLab [#27](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/27)
> **Epic:** E4 — Generic Suggestion Engine · **Branch:** `5-epic-e4-generic-suggestion-engine`
> **Completed:** 2026-07-20 · **Status:** ✅ Done

The real rule plugins that make the engine useful for the August MVP — without
them, `US-E4-API-2`'s engine always returns `None`. Each is a module in
`suggestion_rules/` implementing the `SuggestionRule` interface from
`US-E4-API-2`, producing a plain `title`/`short_message` candidate (AI copy comes
later, in `US-E4-API-4`).

## The task

Implement US-E4-API-3's acceptance criteria: back-to-back meetings → calendar
rule fires; long travel → `travel_time` fires; child birthday minus 7 →
`gift_reminder` fires; overdue task → `tasks_due` fires; and — as a regression
guard against always-firing rules — when **none** of the trigger conditions are
met for any rule, **no** candidates are created. Rules blocked on an unbuilt
dependency must register safely and simply never fire, rather than blocking the
whole story.

## What we found

- `US-E4-API-2`'s `SuggestionRule` interface, `candidate()` builder, and
  `REGISTERED_RULES` registry were in place to implement against.
- The brief (`app/brief/full_brief.py` + its `sections/`) already assembles and
  enriches `calendar`, `travel`, `weather`, `tasks`, and `importantEmails`, so
  rules read straight off `brief_context` rather than re-querying connectors — the
  interface's stated intent.
- `FamilyMember.date_of_birth` (US-E2-API-1) exists for `gift_reminder`.
- Two dependencies were **not** ready: `FamilyMember.term_dates` (US-E8-API-1) and
  any public-holiday data source. Per the epic's own guidance, those rules
  register but stay inert.

## How we solved it

Each rule reads only from `brief_context` (except `gift_reminder`, which reads
`FamilyMember` directly, since birthdays aren't in the brief envelope), and never
writes or executes anything.

- `calendar_schedule.py` — `CalendarScheduleRule` (`priority=6`): fires when two
  of today's non-cancelled, non-all-day events on `brief_context["calendar"]` have
  a gap under `_GAP_THRESHOLD_MINUTES` (15).
- `travel_time.py` — `TravelTimeRule` (`priority=5`): fires when
  `brief_context["travel"]`'s `duration_seconds` ≥ 30 min or `heavy_traffic` is set.
- `weather_context.py` — `WeatherContextRule` (`priority=4`): fires on wet weather,
  reusing the existing `app.travel.travel_planner._weather_is_wet` check rather
  than a second heuristic.
- `gift_reminder.py` — `GiftReminderRule` (`priority=7`): queries
  `FamilyMember.objects(user_id=..., date_of_birth__ne=None, deleted_at=None)` and
  fires when a member's birthday month/day is exactly 7 days out.
- `tasks_due.py` — `TasksDueRule` (`priority=6`): fires on any
  `brief_context["tasks"]` item bucketed `overdue`.
- `meet_upcoming.py` — `MeetUpcomingRule` (`priority=8`): fires on a single event
  with a `meeting_link` starting within 15 minutes — distinct from
  `calendar_schedule`'s gap check.
- `gmail_time_sensitive.py` — `GmailTimeSensitiveRule` (`priority=5`): fires when
  `brief_context["importantEmails"]` has a non-empty `high_priority` or
  `action_required` group.
- `term_date.py` — `TermDateRule`: registered but always returns `None` (no
  `FamilyMember.term_dates` field until US-E8-API-1), documented in the module.
- `public_holiday.py` — `PublicHolidayRule`: registered but always returns `None`
  (no holiday data source exists in the codebase), documented in the module.

All are appended to `REGISTERED_RULES` in `suggestion_rules/__init__.py`.

## Acceptance criteria — result

- [x] Back-to-back meetings → calendar rule fires →
  `test_calendar_schedule_fires_on_back_to_back_events` (with the negative
  `test_calendar_schedule_does_not_fire_with_gaps`,
  `test_calendar_schedule_ignores_cancelled_events`)
- [x] Long travel → `travel_time` fires → `test_travel_time_fires_on_long_commute`
  (plus `test_travel_time_does_not_fire_on_short_commute`,
  `test_travel_time_fires_on_heavy_traffic_even_if_short`)
- [x] Child birthday minus 7 → `gift_reminder` fires →
  `test_gift_reminder_fires_seven_days_before_birthday` (plus
  `test_gift_reminder_does_not_fire_outside_window`,
  `test_gift_reminder_ignores_soft_deleted_members`)
- [x] Overdue task → `tasks_due` fires → `test_tasks_due_fires_on_overdue_task`
  (plus `test_tasks_due_does_not_fire_without_overdue`)
- [x] None of the trigger conditions met → no candidates (regression guard) →
  `test_no_rules_fire_when_no_trigger_conditions_met`
- [x] Rules blocked on an unbuilt dependency register safely and never fire →
  `test_term_date_always_returns_none`, `test_public_holiday_always_returns_none`
- [x] (Coverage for the rest) weather, meet, gmail →
  `test_weather_context_fires_on_rain` / `..._does_not_fire_on_clear_skies`,
  `test_meet_upcoming_fires_within_window` / `..._does_not_fire_without_a_link` /
  `..._does_not_fire_far_in_the_future`, `test_gmail_time_sensitive_fires_on_high_priority` /
  `..._does_not_fire_on_other_groups`; registry integrity →
  `test_all_real_rules_are_registered`

## Tests

`backend/tests/test_suggestion_rules.py` — **22 passed**. A fire/no-fire pair (or
more) per rule, the two inert-rule assertions, the quiet-context regression guard,
and the registry check.

```
pytest tests/test_suggestion_rules.py -p no:cacheprovider -p no:warnings   # 22 passed
```

## Notes / follow-ups

- `term_date` goes live once `US-E8-API-1`'s `term_dates` field ships (wired in
  the E8 suggestion-rule work); `public_holiday` awaits a scoped, approved holiday
  data source.
- Candidates carry only a plain `title`/`short_message`; `US-E4-API-4` overwrites
  the copy and fills `reason` on the selected winner.
