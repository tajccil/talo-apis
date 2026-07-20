# US-E4-API-5 · Post-August plugin stubs (Chat, Groups, News, Keep, Travel)

> **Ticket:** [E4-05](../epics/E4-05-post-august-plugin-stubs-chat-groups-news-keep-travel.md) · GitLab [#29](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/29)
> **Epic:** E4 — Generic Suggestion Engine · **Branch:** `5-epic-e4-generic-suggestion-engine`
> **Completed:** 2026-07-20 · **Status:** ✅ Done

The last story in the E4 chain: five inert stub plugins for future suggestion
sources (Chat, Groups, News, Keep, Travel), each implementing the `US-E4-API-2`
`SuggestionRule` interface and always returning `None`. They prove the interface
generalises to arbitrary future sources — "expansion without rewrite" — without
committing to building any of them now. Intentionally a no-op skeleton, not
partial functionality.

## The task

Implement US-E4-API-5's acceptance criteria: with the stub plugins registered,
running the engine fires no live rules from them; and a stub's `evaluate()`
returns `None` unconditionally (proving the interface works without pretending to
have real logic).

## What we found

- `US-E4-API-2`'s `SuggestionRule` interface and `REGISTERED_RULES` list were in
  place; adding a stub is one import + one line, no special-casing.
- No code for these future sources existed anywhere — so these are deliberately
  minimal skeletons.

## How we solved it

- Five new files under `backend/app/automation/suggestion_rules/`:
  `chat_stub.py` (`ChatStubRule`, `name="chat_stub"`), `groups_stub.py`
  (`GroupsStubRule`), `news_stub.py` (`NewsStubRule`), `keep_stub.py`
  (`KeepStubRule`), and `travel_stub.py` (`TravelStubRule`). Each subclasses
  `SuggestionRule`, has a docstring stating it is an intentional stub for future
  expansion, and its `evaluate(user, brief_context)` returns `None`
  unconditionally. `travel_stub`'s docstring explicitly distinguishes it from the
  **live** `travel_time` rule (US-E4-API-3) so the two are never confused.
- All five appended to `REGISTERED_RULES` in `suggestion_rules/__init__.py`
  alongside the live E4-API-3 rules — the engine handles an arbitrary number of
  registered rules with no special-casing, which is the whole point.

## Acceptance criteria — result

- [x] Stub plugins registered → engine runs → no live rules fire from them →
  `test_stub_rules_never_fire` (only stubs registered → engine returns `None`)
- [x] A stub's `evaluate()` returns `None` unconditionally → same test, plus the
  stubs are exercised inside `test_no_rules_fire_when_no_trigger_conditions_met`
  (they are part of the real `REGISTERED_RULES` there)
- [x] Stubs coexist with real rules without interference →
  `test_stub_rules_coexist_with_real_rules_without_interference` (a firing real
  rule still surfaces correctly with all five stubs registered)
- [x] Each stub has a docstring explaining it's intentionally inert → present in
  all five modules (code review)

## Tests

`backend/tests/test_suggestion_engine.py` — the two stub-specific tests
(`test_stub_rules_never_fire`, `test_stub_rules_coexist_with_real_rules_without_interference`)
are part of that file's **8 passed**. The stubs being registered and inert is also
implicitly covered by `test_suggestion_rules.py::test_no_rules_fire_when_no_trigger_conditions_met`.

```
pytest tests/test_suggestion_engine.py -p no:cacheprovider -p no:warnings   # 8 passed
```

## Notes / follow-ups

- Turning any stub live later is purely additive: replace its `evaluate()` body;
  no engine or registry change needed — which is exactly the "expansion without
  rewrite" this story sets out to prove.
- The `term_date` and `public_holiday` rules (US-E4-API-3) are also inert today,
  but for a different reason (a missing upstream data source, not "future source"),
  so they live with the live rules, not as stubs here.
