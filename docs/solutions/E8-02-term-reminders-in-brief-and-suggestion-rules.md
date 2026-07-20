# US-E8-API-2 · Term reminders in brief and suggestion rules

> **Ticket:** [E8-02](../epics/E8-02-term-reminders-in-brief-and-suggestion-rules.md) · GitLab [#35](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/35)
> **Epic:** E8 — School Term Dates via Chat · **Branch:** `feature/E8-school-term-dates-via-chat`
> **Completed:** 2026-07-20 · **Status:** ✅ Done

Surfaces the term dates confirmed in US-E8-API-1: the Daily Brief
(`GET /api/brief/daily`) gains a `termReminders` list, and the already-registered
inert `term_date` suggestion rule now fires when a child's term is near. Read-only —
nothing is added to the write path.

- **Scope:** the additive `termReminders` brief field + the `term_date` rule body.
- **Out of scope (untouched):** the API-1 extract/confirm flow, other brief fields,
  the suggestion engine's ranking / max-one cap.
- **Zero-regression by design:** two additive edits to approved files + one new shared
  helper; no existing field, route, schema, or the max-one cap changed.

## The task

Add `termReminders` to `get_daily_brief` (one entry per upcoming term date,
soonest-first, `[]` not `null`) and implement the `term_date` rule so it returns a
candidate when a term is upcoming, `None` otherwise — the engine (not the rule) still
enforces "one suggestion".

## What we found

- `brief_service.get_daily_brief` builds a fixed envelope (`brief_service.py:90-101`)
  and did **not** load `FamilyMember`.
- The rule framework (`suggestion_rules/base.py`) is `evaluate(user, brief_context) ->
  Suggestion | None` + a `candidate(...)` helper; `gift_reminder.py` is the exact
  template (reads `FamilyMember` directly, window constant, `_today(brief_context)`).
- `suggestion_rules/term_date.py` already existed as an **inert stub**, already
  imported and registered in `__init__.py` (`REGISTERED_RULES`) — so **no registry
  edit** was needed, only filling in `evaluate`.
- The engine (`suggestion_engine.run_suggestion_engine`) already enforces the max-one
  cap; a rule only ever contributes a candidate.

## How we solved it

**New file**
- `app/brief/term_reminders.py` — `TERM_REMINDER_WINDOW_DAYS = 14` and
  `upcoming_term_reminders(user, today)`: owner-scoped, soft-delete-aware, one entry
  per upcoming term, `days_until` = day-count to the **earliest qualifying boundary**,
  and a **total-order** sort key `(days_until, start_date, end_date, child_name.casefold(),
  child_name, label, family_member_id)` so the output is deterministic across runs
  regardless of document order. Shared by the brief and the rule (single source of truth).

**Existing files (additive)**
- `app/brief/brief_service.py` — `"termReminders": []` added to the envelope, populated
  best-effort by `_enrich_term_reminders` (an error leaves `[]`; the brief never fails).
- `app/automation/suggestion_rules/term_date.py` — `evaluate` now calls the shared helper
  and returns a `candidate(...)` built from the soonest entry, else `None`. `name`
  unchanged, so registration and the registered-rules assertion are untouched.
- Docs: `API_DOCUMENTATION.md` (`GET /api/brief/daily` response gains `termReminders`).

## Deterministic ordering (pinned)

- **Aggregation:** one entry **per upcoming term date** (never merged) — Epic AC.
- **`days_until`:** days to the earliest **qualifying** boundary (start if in-window,
  else the end of an in-progress term); always `>= 0` — Epic "the nearer of the two dates".
- **Total sort order** (key 1 from the Epic; 2–6 chosen for a chronological-then-readable,
  tie-free order): `days_until ↑, start_date ↑, end_date ↑, child_name.casefold() ↑,
  child_name ↑, label ↑, family_member_id ↑`. The unique `family_member_id` guarantees no
  residual ties, so repeated executions are byte-identical.

## Acceptance criteria — result

- [x] term_dates on child → `termReminders` shown → `test_daily_brief_includes_term_reminders_when_upcoming`
- [x] term_date rule upcoming → candidate → `test_fires_when_term_starts_soon`
- [x] no term_dates → `termReminders` is `[]` (not null/missing) →
  `test_daily_brief_term_reminders_empty_when_no_upcoming_dates`, `test_daily_brief_response_envelope_has_null_placeholders`
- [x] multiple children upcoming → one entry per date, soonest-first →
  `test_multiple_children_same_reminder_date_order_by_name`, `test_one_child_multiple_upcoming_terms_are_separate_entries`
- [x] rule only contributes a candidate; engine keeps the cap → `test_uses_the_soonest_term_when_several_upcoming` (returns a single `Suggestion`); engine behaviour unchanged.

## Tests

New `tests/test_term_reminders.py` (14 — window, `days_until`, tie-breaking, and
determinism across repeated + shuffled-insert executions) and
`tests/test_suggestion_rules_term_date.py` (7). Updated `tests/test_brief_api.py`
(envelope set + 2) and the stub test in `tests/test_suggestion_rules.py`.

```
pytest tests/test_term_reminders.py tests/test_suggestion_rules_term_date.py \
       tests/test_suggestion_rules.py tests/test_brief_api.py -q      # all passed
pytest -p no:cacheprovider -p no:warnings                            # full suite green
```

## Notes / follow-ups

- The suggestion engine builds its `brief_context` from the **full** brief
  (`GET /api/brief`); `termReminders` lives on the **events-only** `GET /api/brief/daily`.
  They are independent deliverables that share the one window/order helper.
- Window is a named constant (`TERM_REMINDER_WINDOW_DAYS = 14`); a future per-user
  configurable window would be an additive change to the helper only.
