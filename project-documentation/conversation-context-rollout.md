# Conversation Context V2 — Rollout

## Feature flags

| Name | Env | Config | Default |
|---|---|---|---|
| Context-aware tool routing V2 | `CONTEXT_AWARE_TOOL_ROUTING_V2` | `Config.CONTEXT_AWARE_TOOL_ROUTING_V2` | `true` |
| Shadow classifier (no short-circuit) | `CONTEXT_ROUTING_SHADOW` | `Config.CONTEXT_ROUTING_SHADOW` | `false` |
| Result-set TTL (seconds) | `CONTEXT_RESULT_SET_TTL_SECONDS` | `Config.CONTEXT_RESULT_SET_TTL_SECONDS` | `7200` (2h) |

Tests may force flags via config dict / env.

## Recommended stages

1. Local unit/orchestration tests  
2. CI suite  
3. taj-dev internal (`CONTEXT_AWARE_TOOL_ROUTING_V2=true`)  
4. Shadow mode on taj-dev (`CONTEXT_ROUTING_SHADOW=true`, V2 optionally `false`)  
5. Percentage rollout (ops)  
6. Full release  

## Shadow mode

When `CONTEXT_ROUTING_SHADOW=true` and `CONTEXT_AWARE_TOOL_ROUTING_V2=false`:

- Legacy router executes tools as today.  
- V2 classifier still runs and emits structured `tool_decision` JSON logs.  
- `shadow_disagree=true` when V2 would have reused context (analysis/selection/refinement/correction).  
- Never duplicates external writes.

When both flags are true, V2 short-circuits as usual and still emits structured logs.

## Rollback

1. `CONTEXT_AWARE_TOOL_ROUTING_V2=false` on the deployment.  
2. Restart backend workers/API.  
3. Confirm logs show V2 short-circuits skipped (or only `shadow_only` decisions if shadow is on).  
4. No Mongo rollback; `schema_version` / `total_count` fields are additive.  

## Release checklist

- [x] Inventory + ADR + this rollout note  
- [x] ActiveResultSet helpers (adapt existing fields) + `total_count` / shown vs all  
- [x] Follow-up classifier (retrieval/analysis/refinement/selection/inspection/action/correction/switch/new)  
- [x] Email list analysis without new search (priority, classify, summarize, reply/action cues)  
- [x] Email in-memory refinement (human/CI/newsletter filters)  
- [x] Pagination honesty (132 vs 8, show more, out-of-range ordinal)  
- [x] Sender select against active list + ambiguity clarify  
- [x] Calendar list analysis without new search  
- [x] Contact ordinal selection isolation  
- [x] Tasks result-set adapter (`last_task_results`)  
- [x] Correction: “I meant the emails” restores Gmail context  
- [x] Misrouting guards (analysis after email ≠ calendar/LinkedIn)  
- [x] Structured ToolDecision JSON logging (`app.automation.tool_decision`)  
- [x] Shadow mode flag + disagreement logging  
- [x] Staleness TTL + bounded `recent_result_sets` eviction  
- [x] Regression tests (email matrix + calendar + correction + ordinal + pagination + shadow + staleness)  
- [ ] Production metrics dashboard / alerts on pronoun-like Gmail queries  
- [ ] Percentage rollout tooling  

## Shipped vs deferred

### Done (this branch)

- PR1 email multi-turn matrix gaps (refinement, summary, pagination honesty, sender select, misrouting) on top of `3f0ba7a`  
- PR2 typed state hardening (`total_count`, TTL eviction, tasks adapter)  
- PR3 classifier + `CONTEXT_ROUTING_SHADOW`  
- PR4 calendar/contacts reuse (foundation) + tasks adapter  
- PR7 observability structured logs + rollout checklist  

### Still deferred

- Full cross-source action workflows (“add that deadline to calendar” with linked entities)  
- Ambiguity UX for “reply to her” / “delete those” beyond sender multi-match clarify  
- Failure-matrix tests (timeout, auth expired, malformed tool payload)  
- LinkedIn connector (absent) / isolation polish beyond refuse path  
- Bulk task complete / bulk refuse-mail product features  
- Live “show more” page-token fetch (currently honest defer + page_token echo)  
- Production alerts / metrics pipeline  

## Observability

Logger: `app.automation.tool_decision`  
Payload (JSON): `follow_up_kind`, `active_source`, `result_set_id`, `selected_tool`,
`reason`, `reuse_context`, `shadow_disagree`, `shadow_mode`, `resolved_refs`.
