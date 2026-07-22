# US-E4-API-2 · Suggestion engine and rule plugin framework

> **Ticket:** [E4-02](../epics/E4-02-suggestion-engine-and-rule-plugin-framework.md) · GitLab [#26](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/26)
> **Epic:** E4 — Generic Suggestion Engine · **Branch:** `5-epic-e4-generic-suggestion-engine`
> **Completed:** 2026-07-20 · **Status:** ✅ Done

The second story in the E4 chain: the orchestrator that turns the registered rule
plugins into **at most one** suggestion per Daily Brief load, and the plugin
interface that `US-E4-API-3` (real rules) and `US-E4-API-5` (stubs) both
implement. This story owns that interface — it is defined once, in
`suggestion_rules/base.py`, and not redefined anywhere else.

## The task

Implement US-E4-API-2's acceptance criteria: on brief load, running the rules
returns **max one** suggestion; if no rules fire, no suggestion; if multiple rules
fire simultaneously, **exactly one** is selected via a ranking (even a simple
placeholder one, since AI ranking lands in `US-E4-API-4`). Plus a documented,
implementable plugin contract for the downstream stories.

## What we found

- No rule-plugin framework existed anywhere yet.
- `US-E4-API-1`'s `Suggestion` model was in place to save the winner to
  (`status="generated"`).
- The codebase already favours an explicit "plugins register themselves" list
  over filesystem/entry-point auto-discovery — `app.integrations.google.registry.
  CONNECTOR_CLASSES` and `app.automation.intent_router._RULES` are the precedent —
  so the registry follows that (small, inspectable, no plugin-loader machinery).
- `app/brief/full_brief.py::get_full_brief` already assembles the `brief_context`
  dict (`calendar`, `weather`, `travel`, `tasks`, `importantEmails`, ...), so
  rules receive that rather than each re-fetching the same data.

## How we solved it

- `app/automation/suggestion_rules/base.py` — the `SuggestionRule` interface: a
  small, stateless object with a `name` (which must equal the returned
  suggestion's `source`) and `evaluate(user, brief_context) -> Suggestion | None`
  (fire = an unsaved candidate, no-fire = `None`). A `candidate(...)` helper
  builds the unsaved `Suggestion` with `user_id`/`source` filled in, so concrete
  rules never construct one by hand. The docstring is the contract the downstream
  stories implement against.
- `app/automation/suggestion_rules/__init__.py` — `REGISTERED_RULES`, an explicit
  import list plus a literal list. (This story defines the registry mechanism;
  the actual rules/stubs are appended by `US-E4-API-3`/`US-E4-API-5`.)
- `app/automation/suggestion_engine.py::run_suggestion_engine(user, config,
  brief_context)` — iterates `REGISTERED_RULES`, calls each via
  `_guarded_evaluate` (one rule raising must never stop the others — the same
  guard-and-log shape `full_brief.py` uses for its sections), collects the
  non-`None` candidates, and returns `None` if none fired. Otherwise it ranks:
  `suggestion_ai.rank_and_personalize` (US-E4-API-4) first, falling back to
  `placeholder_rank` — a deterministic "highest declared `priority`, ties keep
  the first-registered candidate" `max` — whenever AI is disabled/unavailable.
  The winner is saved once with `status="generated"`. The placeholder is a
  standalone function so US-E4-API-4 could layer AI on top without deleting it.

## Acceptance criteria — result

- [x] Brief load runs rules → max one suggestion returned → the engine saves a
  single winner; `test_engine_returns_one_suggestion_when_one_rule_fires`
- [x] No rules fire → no suggestion (`None`) → `test_engine_returns_none_when_no_rules_fire`
- [x] Multiple rules fire → exactly one selected via ranking →
  `test_engine_picks_exactly_one_when_multiple_rules_fire`
- [x] Winner saved with `generated` status → `test_engine_saves_suggestion_with_generated_status`
- [x] Resilience: one rule raising doesn't stop the others →
  `test_one_raising_rule_does_not_stop_the_others`; all rules raising → `None` →
  `test_all_rules_raising_returns_none`
- [x] Placeholder ranking used when AI is unavailable →
  `test_engine_falls_back_to_placeholder_when_ai_disabled` (in `test_suggestion_ai.py`)

## Tests

`backend/tests/test_suggestion_engine.py` — **8 passed**. Uses mock rules
(patching `REGISTERED_RULES`) to exercise none-fire, one-fire, multi-fire
single-selection, generated-status save, and per-rule exception isolation. (The
two stub-coexistence tests here are described in the `US-E4-API-5` doc.)

```
pytest tests/test_suggestion_engine.py -p no:cacheprovider -p no:warnings   # 8 passed
```

## Notes / follow-ups

- The engine signature takes `config` explicitly (the Flask config dict) so it
  can reach Gemini settings for `US-E4-API-4` without importing app context.
- `run_suggestion_engine` is called from `app/brief/full_brief.py` (guarded, lazy
  import) to populate `topSuggestion`, and from the `/api/suggestions/generate`
  endpoint — both additive, covered by `US-E4-API-3`/`US-E4-API-4` docs.
