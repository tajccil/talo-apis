# US-E4-API-5 · Post-August plugin stubs Chat Groups News Keep Travel

> **Epic:** [E4 — Generic Suggestion Engine](E4-00-epic-generic-suggestion-engine.md) · Priority **P2** · Due **2026-08-08**  
> **Milestone:** Phase 2 — W5 Suggestion Engine · GitLab [#29](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/29)  
> **Branch:** `feature/E4-generic-suggestion-engine`  
> **Status:** ⬜ Todo

#### User story
**AS A** engineering
**I WANT** plugin interface for future sources
**SO THAT** expansion without rewrite

#### Acceptance criteria
- Given stub plugins registered when engine runs then no live rules fire
- Given a stub plugin's `evaluate()` is called then it returns `None` unconditionally (proves the interface works without pretending to have real logic)

#### Context
Last story in the E4 build chain. Proves the plugin interface from `US-E4-API-2` generalizes to future suggestion sources (Chat, Groups, News, Keep, Travel) beyond the August-live set in `US-E4-API-3`, without committing to building any of them now.

#### Current codebase state
- Depends on `US-E4-API-2`'s `SuggestionRule` interface existing.
- No code for these future sources exists anywhere — this story is intentionally a no-op skeleton, not partial functionality.

#### Scope
- In scope: one stub module per named future source (Chat, Groups, News, Keep, Travel — five stubs, per the deliverable list), each implementing the `SuggestionRule` interface and always returning `None`, registered in `suggestion_rules/__init__.py::REGISTERED_RULES` alongside the real E4 API-3 rules.
- Out of scope: any real logic for these sources — implementing them is explicitly future/unscoped work.

#### Technical approach
- Five new files under `backend/app/automation/suggestion_rules/`: `chat_stub.py`, `groups_stub.py`, `news_stub.py`, `keep_stub.py`, `travel_stub.py` — each a minimal class implementing `evaluate(user, brief_context) -> None`, with a docstring noting it's an intentional stub for future expansion.
- Register all five in `REGISTERED_RULES` — this proves the engine handles an arbitrary number of registered rules without special-casing, satisfying "expansion without rewrite."

#### Test plan
Extend `backend/tests/test_suggestion_engine.py`:
- `test_stub_rules_never_fire` — with only stub rules registered (mock `REGISTERED_RULES`), engine returns `None`.
- `test_stub_rules_coexist_with_real_rules_without_interference` — mix a firing real rule (from `US-E4-API-3`) with all five stubs registered, confirm the real rule's candidate still surfaces correctly.

#### Manual verification
Code review is sufficient here given the acceptance criteria are purely "does nothing" — confirm via the test suite that stubs are registered and inert.

#### Definition of done
- [ ] All acceptance criteria pass (automated tests green)
- [ ] Each stub has a docstring explaining it's intentionally inert pending future scope
- [ ] No P0/P1 bugs open
- [ ] MR targets `stage`, branch `feature/29-post-august-plugin-stubs`

#### Dependencies
- Depends on: US-E4-API-2 (plugin interface)

#### Details
| Field | Value |
|-------|-------|
| Epic | E4 — Generic Suggestion Engine |
| Repo | talo-apis |
| Week | W5 |
| Deadline | 2026-08-08 |
| Dependencies | US-E4-API-2 |
| Deliverables | stub plugins registered only |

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
- [ ] Ticket [#29](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/29) status updated

