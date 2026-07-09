# US-E4-API-2 · Suggestion engine and rule plugin framework

> **Epic:** [E4 — Generic Suggestion Engine](E4-00-epic-generic-suggestion-engine.md) · Priority **P0** · Due **2026-08-08**  
> **Milestone:** Phase 2 — W5 Suggestion Engine · GitLab [#26](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/26)  
> **Branch:** `feature/E4-generic-suggestion-engine`  
> **Status:** ⬜ Todo

#### User story
**AS A** user
**I WANT** one ranked suggestion on brief
**SO THAT** MVP proactive value

#### Acceptance criteria
- Given brief load when rules run then max one suggestion returned
- Given no rules fire then no suggestion
- Given multiple rules fire simultaneously then exactly one is selected (ranking, even a simple one, before AI ranking lands in US-E4-API-4)

#### Context
Second story in the E4 build chain. Defines the plugin interface that `US-E4-API-3` (real rule plugins) and `US-E4-API-5` (stub plugins) both implement — **this story owns that interface, don't redefine it elsewhere.**

#### Current codebase state
- Depends on `US-E4-API-1`'s `Suggestion` model existing.
- No rule-plugin framework exists yet anywhere in the codebase — this is new, though the shape is similar in spirit to the existing `intent_router.py`'s rule-list pattern (small, inspectable, no heavyweight plugin-loading machinery needed for ~10 plugins).

#### Scope
- In scope: `suggestion_engine.py` orchestrator, `suggestion_rules/` package with the plugin interface (no real plugins yet — those are `US-E4-API-3`), a placeholder ranking that just picks the first/highest-priority candidate (real AI ranking is `US-E4-API-4`).
- Out of scope: any actual rule logic (calendar/travel/gift/etc. — `US-E4-API-3`), AI-generated copy (`US-E4-API-4`).

#### Technical approach
- **Plugin interface contract** (defined here, used by `US-E4-API-3`/`US-E4-API-5`): each rule plugin is a callable/class with a consistent shape, e.g.:
  ```python
  class SuggestionRule:
      name: str  # matches Suggestion.source
      def evaluate(self, user, brief_context) -> Suggestion | None:
          """Return a candidate Suggestion (unsaved) or None if the rule doesn't fire."""
  ```
  `brief_context` is whatever `US-E3-API-1`'s brief service already assembled (events, weather, travel) — passed in rather than each rule independently re-fetching the same data.
- New `backend/app/automation/suggestion_engine.py::run_suggestion_engine(user, brief_context) -> Suggestion | None`:
  - Iterate registered rules (`suggestion_rules/__init__.py::REGISTERED_RULES` list), call `.evaluate()` on each, collect non-`None` candidates.
  - If none fire, return `None` (no suggestion — per AC).
  - If any fire, pick one (placeholder ranking: highest declared `priority` on the plugin, or just the first — document the placeholder logic clearly since `US-E4-API-4` replaces it with AI ranking).
  - Save the chosen candidate as a `Suggestion` (`status="generated"`).
- New empty `backend/app/automation/suggestion_rules/__init__.py` — the package `US-E4-API-3`/`US-E4-API-5` add real/stub modules into.

#### Test plan
New `backend/tests/test_suggestion_engine.py`:
- `test_engine_returns_none_when_no_rules_fire` (mock rules all returning `None`)
- `test_engine_returns_one_suggestion_when_one_rule_fires`
- `test_engine_picks_exactly_one_when_multiple_rules_fire` (mock two firing, assert exactly one `Suggestion` is created)
- `test_engine_saves_suggestion_with_generated_status`

#### Manual verification
Since no real rules exist yet in this story, verification is via the test suite plus a manual smoke test with a trivial mock rule registered temporarily to confirm the engine wiring end-to-end.

#### Definition of done
- [ ] All acceptance criteria pass (automated tests green, using mock rules since real ones land in US-E4-API-3)
- [ ] Plugin interface documented in code (docstring) clearly enough for US-E4-API-3/US-E4-API-5 to implement against without re-asking
- [ ] No P0/P1 bugs open
- [ ] MR targets `stage`, branch `feature/26-suggestion-engine-rule-plugin-framework`

#### Dependencies
- Depends on: US-E4-API-1 (Suggestion model), US-E3-API-1 (brief context input)
- Blocks: US-E4-API-3 (real rule plugins), US-E4-API-4 (AI ranking replaces placeholder), US-E4-API-5 (stub plugins)

#### Details
| Field | Value |
|-------|-------|
| Epic | E4 — Generic Suggestion Engine |
| Repo | talo-apis |
| Week | W5 |
| Deadline | 2026-08-08 |
| Dependencies | US-E3-API-1 |
| Deliverables | suggestion_engine.py; suggestion_rules/ |

#### Development workflow (CAT 10)
- Branch: `feature/<issue-iid>-<short-slug>` (use GitLab issue IID after creation)
- MR target: `stage` (requires approver review per CortexCraft CI/CD standard)
- Definition of done: all acceptance criteria pass; no P0/P1 bugs

#### Standards applicable
- [ ] CAT 15 (API)

---
_Assigned by **tajccil** per Phase 2 plan. Source: `talo/epics-and-stories.csv`._

---

## Definition of Done (local workflow)

- [ ] Implementation complete
- [ ] All acceptance criteria above verified
- [ ] Tests written and passing (all test cases green)
- [ ] Committed on branch `feature/E4-generic-suggestion-engine` and pushed to GitLab
- [ ] Ticket [#26](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/26) status updated

