# US-E4-API-4 · Suggestion AI ranking and copy personalisation

> **Epic:** [E4 — Generic Suggestion Engine](E4-00-epic-generic-suggestion-engine.md) · Priority **P1** · Due **2026-08-08**  
> **Milestone:** Phase 2 — W5 Suggestion Engine · GitLab [#28](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/28)  
> **Branch:** `feature/E4-generic-suggestion-engine`  
> **Status:** ⬜ Todo

#### User story
**AS A** user
**I WANT** personalised suggestion copy and reason
**SO THAT** I understand why it matters

#### Acceptance criteria
- Given multiple candidates when AI ranks then top selected
- Given selected when AI runs then short_message and reason filled
- Given no rule match when AI runs then no suggestion created
- Given the Gemini call fails or times out then fall back to the placeholder ranking from US-E4-API-2 rather than failing the whole brief load (mirrors "API fail then brief still loads")

#### Context
Replaces `US-E4-API-2`'s placeholder ranking with real AI-driven selection and copy. Depends on `US-E4-API-3`'s rule plugins producing real candidates to rank.

#### Current codebase state
- `backend/app/automation/llm_extractor.py` already has a working Gemini client integration (used for automation intent extraction) — reuse that exact client setup/config (API key handling, timeout pattern) rather than building a second Gemini integration from scratch.
- NFR: "Gemini calls: 30s timeout" — apply the same timeout convention `llm_extractor.py` already uses, if it has one; otherwise introduce it here and note it should also apply there.

#### Scope
- In scope: `suggestion_ai.py` — given multiple candidate `Suggestion`s from the rule plugins, ask Gemini to pick the most relevant one and generate `short_message`/`reason` copy for it.
- Out of scope: changing the rule plugins themselves, changing the `Suggestion` model.

#### Technical approach
- New `backend/app/automation/suggestion_ai.py::rank_and_personalize(user, candidates) -> Suggestion | None`:
  - If `candidates` is empty, return `None` immediately (no Gemini call needed — per AC "no rule match then no suggestion created").
  - If exactly one candidate, still run it through AI for copy personalization (not just ranking) — or skip ranking but still generate `short_message`/`reason` for consistency; decide and document which, since the AC only explicitly covers the multi-candidate ranking case.
  - Build a prompt listing candidates (source, raw title, priority) + relevant `brief_context`, ask Gemini to return the chosen `source` plus a `short_message` and `reason` — parse the response the same way `llm_extractor.py` parses its Gemini responses (reuse existing JSON-parsing/retry conventions if any exist there).
  - Wrap the Gemini call in the 30s timeout; on any failure (timeout, malformed response), fall back to `US-E4-API-2`'s placeholder ranking logic (import and call it directly) rather than duplicating that logic here.
  - Update the selected `Suggestion`'s `short_message`/`reason` fields and save.
- Wire into `suggestion_engine.py::run_suggestion_engine` — replace the placeholder selection call with `suggestion_ai.rank_and_personalize`, keeping the placeholder function itself intact as the fallback path.

#### Test plan
New `backend/tests/test_suggestion_ai.py` (mock the Gemini call, no live API calls in tests):
- `test_rank_and_personalize_returns_none_for_empty_candidates`
- `test_rank_and_personalize_picks_top_candidate_and_fills_copy` (mock Gemini response)
- `test_rank_and_personalize_falls_back_on_gemini_timeout`
- `test_rank_and_personalize_falls_back_on_malformed_gemini_response`

#### Manual verification
With two candidate suggestions present (e.g. via the rule plugins from `US-E4-API-3`), load the brief and confirm the returned suggestion has non-empty `short_message`/`reason` fields that plausibly relate to the chosen source.

#### Definition of done
- [ ] All acceptance criteria pass (automated tests using mocked Gemini calls)
- [ ] Fallback-to-placeholder path verified explicitly (not just the happy path)
- [ ] `API_DOCUMENTATION.md` updated if the brief response shape gains any new fields (it shouldn't — `short_message`/`reason` already exist on the `Suggestion` model per `US-E4-API-1`)
- [ ] No P0/P1 bugs open
- [ ] MR targets `stage`, branch `feature/28-suggestion-ai-ranking-personalisation`

#### Dependencies
- Depends on: US-E4-API-3 (real candidates to rank)

#### Details
| Field | Value |
|-------|-------|
| Epic | E4 — Generic Suggestion Engine |
| Repo | talo-apis |
| Week | W5 |
| Deadline | 2026-08-08 |
| Dependencies | US-E4-API-2 |
| Deliverables | suggestion_ai.py; Gemini |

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
- [ ] Ticket [#28](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/28) status updated

