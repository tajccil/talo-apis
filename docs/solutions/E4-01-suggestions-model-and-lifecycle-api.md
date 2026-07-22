# US-E4-API-1 · Suggestions model and lifecycle API

> **Ticket:** [E4-01](../epics/E4-01-suggestions-model-and-lifecycle-api.md) · GitLab [#25](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/25)
> **Epic:** E4 — Generic Suggestion Engine · **Branch:** `5-epic-e4-generic-suggestion-engine`
> **Completed:** 2026-07-20 · **Status:** ✅ Done

The first story in Epic E4's build chain: one shared `Suggestion` model and
lifecycle API that every suggestion category (calendar, travel, gift, tasks,
term-date, ...) flows through, rather than a bespoke state machine per category —
that's the "generic" in the epic name. This story is purely the data model and
its status transitions; it is agnostic to how a suggestion gets created (the
engine is `US-E4-API-2`, real rules `US-E4-API-3`, AI copy `US-E4-API-4`).

## The task

Implement US-E4-API-1's acceptance criteria: a `Suggestion` model with a
lifecycle status field; `view`/`accept`/`dismiss`/`snooze` endpoints with correct
status transitions; snooze-until resurfacing when the brief reloads after the
time passes; and — crucially — a status transition that doesn't make sense (e.g.
dismissing an already-completed suggestion) rejected with a clear error, not a
silent no-op. Everything scoped to the owning user so one user can never read or
act on another's suggestion.

## What we found

- No `Suggestion` model existed anywhere in `backend/app/models/` before this
  story.
- The soft-delete + UUID + `created_at`/`updated_at` conventions were already
  established (e.g. `app/models/family_member.py`), so the model follows those.
- The thin-route + service split, `@login_required`, and `g.current_user`-scoped
  lookups were the established shape for the API layer.
- Epic E5's activity log (`app/services/activity_log_service.py`) already exposed
  `record_suggestion_outcome`, so `accept`/`complete` link outcomes by
  `suggestion_id` without new wiring here.

## How we solved it

- `app/models/suggestion.py` — the `Suggestion` document: `user_id`, `source`
  (the rule plugin's name, `Suggestion.source == SuggestionRule.name`), `title`,
  `short_message`, `reason` (nullable until AI ranking fills it), `priority`
  (IntField), `status`, `snoozed_until`, `metadata` (DictField, source-specific
  payload), plus `archived_at` and timestamps. The eight statuses
  (`generated|displayed|viewed|accepted|dismissed|snoozed|completed|expired`)
  match the Functional Requirements' state list. A module-level
  `_ALLOWED_TRANSITIONS` map defines the legal moves; `transition(new_status)`
  raises `InvalidTransition` for any move not in the map (and terminal states —
  `dismissed`/`completed`/`expired` — transition nowhere), so a nonsensical move
  is an error, never a silent no-op. `archive()` is orthogonal to `status` (it
  hides from the default list from any status, mirroring the soft-delete
  convention) rather than being a ninth status value.
- `app/services/suggestion_service.py` — the lifecycle logic, every operation
  scoped by `(id, user_id)` (a malformed id returns `None`, becoming a 404).
  `resurface_due_snoozed(user)` flips `snoozed` suggestions whose `snoozed_until`
  has passed back to `displayed`; `list_suggestions` calls it first so callers
  never see a stale `snoozed` past its time — this is the resurfacing contract
  `US-E4-API-2`'s engine relies on. `snooze` parses the ISO-8601 `until`,
  rejecting a malformed or non-future value. `accept`/`complete` additionally
  record an activity-log outcome (Epic E5).
- `app/api/suggestions.py` — `suggestions_bp` at `/api/suggestions`, all
  `@login_required`: `POST /<id>/view|accept|complete|dismiss|snooze|expire|archive`,
  `GET ""` (list, with `?status=` and `?include_archived=`), and `POST /generate`
  (on-demand engine run, added for `US-E4-API-2`). A not-found returns 404
  (existence never leaked), an invalid transition returns 409, and a bad snooze
  body returns 400.

## Acceptance criteria — result

- [x] Rule fires → suggestion created with status `generated` → the model defaults
  `status` to `STATUS_GENERATED`; verified via the engine save path in
  `test_engine_saves_suggestion_with_generated_status` (US-E4-API-2) and the
  lifecycle tests here that start from a `generated` suggestion.
- [x] view/accept/dismiss/snooze endpoints transition status correctly →
  `test_lifecycle_view_accept`, `test_lifecycle_dismiss`,
  `test_snooze_sets_snoozed_until` (plus `test_complete_transition`, `test_expire`)
- [x] Snooze-until passed → resurfaced on next load →
  `test_snooze_resurfaces_after_time_passes`
- [x] Nonsensical transition rejected with a clear error, not a silent no-op →
  `test_rejects_invalid_transition` (409 `invalid_transition`)
- [x] Scoped to the owning user (no cross-user reads/writes) →
  `test_scoped_to_user`, `test_complete_scoped_to_user`,
  `test_unknown_and_malformed_id_both_404`, `test_complete_unknown_and_malformed_id_both_404`
- [x] Snooze rejects a past/malformed `until` (400, not a silent forever-snooze)
  → `test_snooze_requires_a_future_until`
- [x] Archive hides from the default list but is orthogonal to status →
  `test_archive_hides_from_default_list_but_not_from_include_archived`,
  `test_archive_works_from_a_terminal_status`

## Tests

`backend/tests/test_suggestions_api.py` — **19 passed**. Covers auth, empty list,
each lifecycle transition, snooze validation and resurfacing, invalid-transition
rejection, user scoping, 404 on unknown/malformed ids, status filtering, archive,
and the `/generate` endpoint.

```
pytest tests/test_suggestions_api.py -p no:cacheprovider -p no:warnings   # 19 passed
```

## Notes / follow-ups

- `POST /generate` and the brief `topSuggestion` integration live in this
  blueprint / the brief but are exercised by `US-E4-API-2`+ — see those docs.
- `reason` stays null until `US-E4-API-4`'s AI ranking runs (and stays null when
  AI degrades to the placeholder fallback).
- Erasure of this model (Epic E2) constructs a bare `Suggestion(user_id=...)`, so
  `source`/`title` are deliberately not `required` at the schema level; the
  application-level guarantee is the rule `candidate()` builder and the engine
  save path.
