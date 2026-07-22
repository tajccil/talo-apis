# US-E4-API-4 · Suggestion AI ranking and copy personalisation

> **Ticket:** [E4-04](../epics/E4-04-suggestion-ai-ranking-and-copy-personalisation.md) · GitLab [#28](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/28)
> **Epic:** E4 — Generic Suggestion Engine · **Branch:** `5-epic-e4-generic-suggestion-engine`
> **Completed:** 2026-07-20 · **Status:** ✅ Done

Replaces `US-E4-API-2`'s placeholder ranking with real Gemini-driven selection
and copy: given the candidates the rule plugins (`US-E4-API-3`) produced, Gemini
picks the single most relevant one and writes its user-facing `short_message` and
`reason`. Critically, an AI outage must never fail the brief — it falls back to
the deterministic placeholder ranking that already exists.

## The task

Implement US-E4-API-4's acceptance criteria: multiple candidates → AI ranks →
top selected; the selected candidate gets `short_message` and `reason` filled; no
rule match → no suggestion (no wasted Gemini call); and a Gemini failure or
timeout falls back to the `US-E4-API-2` placeholder ranking rather than failing
the whole brief load (mirroring the "API fails then brief still loads" NFR).

## What we found

- `US-E4-API-3`'s rules were producing real candidates to rank.
- `US-E4-API-2`'s `suggestion_engine.placeholder_rank` (highest `priority`,
  first-registered wins ties) already existed as a standalone function — the exact
  fallback this story needs, so it is imported and reused, not duplicated.
- The Gemini call shape was already established in
  `app/automation/llm_extractor.py::_post_json` (systemInstruction + JSON-mode
  `generationConfig`, a `CircuitBreaker`-wrapped POST, degrade-to-`None` on any
  failure). Each Gemini-calling module in the codebase keeps its own small local
  copy of that shape rather than sharing one, so this follows the same convention.
- The NFR "Gemini calls: 30s timeout" set the timeout convention.

## How we solved it

- `app/automation/suggestion_ai.py::rank_and_personalize(config, user, candidates)
  -> Suggestion | None` — returns `None` immediately for empty candidates or when
  AI is disabled/unconfigured (`is_enabled` gates on `LLM_ASSIST_ENABLED` +
  `GEMINI_API_KEY`), so no Gemini call is made when there's nothing to rank. It
  builds a prompt of `{source, title, priority}` per candidate, POSTs to Gemini in
  JSON mode through its **own** `CircuitBreaker(name="gemini-suggestions")` (a
  separate breaker from `llm_extractor`'s, so a ranking outage can't trip or be
  masked by chat's intent-extraction breaker), with a 30s timeout
  (`SUGGESTION_AI_TIMEOUT_SECONDS`, defaulting to 30). On a successful response it
  maps the chosen `source` back to the candidate object and overwrites its
  `short_message`/`reason` (only when the model returned non-empty strings).
  **Every** failure path — network error/timeout, non-200, unparseable JSON, or an
  unrecognised `source` — logs and returns `None`, never raising.
- `app/automation/suggestion_engine.py::run_suggestion_engine` — calls
  `suggestion_ai.rank_and_personalize` first, and on `None` falls back to
  `placeholder_rank(candidates)`, then saves the single winner with
  `status="generated"`. The placeholder function from `US-E4-API-2` is kept intact
  as that fallback path.

## Acceptance criteria — result

- [x] Multiple candidates → AI ranks → top selected + copy filled →
  `test_rank_and_personalize_picks_top_candidate_and_fills_copy`
- [x] No rule match → no suggestion (no Gemini call) →
  `test_rank_and_personalize_returns_none_for_empty_candidates` (and
  `test_rank_and_personalize_returns_none_when_disabled`)
- [x] Gemini fails/times out → fall back to placeholder, brief still loads →
  `test_rank_and_personalize_falls_back_on_gemini_timeout`,
  `test_rank_and_personalize_falls_back_on_http_error`,
  `test_rank_and_personalize_falls_back_on_malformed_gemini_response`,
  `test_rank_and_personalize_falls_back_on_unrecognised_source`
- [x] Engine uses the placeholder when AI is unavailable end-to-end →
  `test_engine_falls_back_to_placeholder_when_ai_disabled`

## Tests

`backend/tests/test_suggestion_ai.py` — **8 passed**. The Gemini call is mocked
throughout (no live API calls): happy-path ranking + copy, the two no-call short
circuits, each failure/fallback mode, and the engine-level fallback.

```
pytest tests/test_suggestion_ai.py -p no:cacheprovider -p no:warnings   # 8 passed
```

## Notes / follow-ups

- The brief response shape gains no new fields — `short_message`/`reason` already
  exist on the `Suggestion` model (US-E4-API-1); this story only populates them.
- `reason` remains `null` whenever AI degrades to the placeholder, by design.
- The default model is `gemini-2.5-pro` (`GEMINI_MODEL` override), `temperature`
  0.3, grounded strictly in the candidate facts by the system prompt.
