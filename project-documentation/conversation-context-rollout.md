# Conversation Context V2 — Rollout

## Feature flags

| Name | Env | Config | Default |
|---|---|---|---|
| Context-aware tool routing V2 | `CONTEXT_AWARE_TOOL_ROUTING_V2` | `Config.CONTEXT_AWARE_TOOL_ROUTING_V2` | `true` (foundation); set `false` to disable instantly |
| Shadow classifier | `CONTEXT_ROUTING_SHADOW` | `Config.CONTEXT_ROUTING_SHADOW` | `false` |
| Result-set TTL (seconds) | `CONTEXT_RESULT_SET_TTL_SECONDS` | `Config.CONTEXT_RESULT_SET_TTL_SECONDS` | `7200` (2h) |

Tests may force flags on/off via config dict / env.

## Recommended stages

1. Local unit/orchestration tests  
2. CI suite  
3. taj-dev internal (`CONTEXT_AWARE_TOOL_ROUTING_V2=true`)  
4. **Shadow mode** — set `CONTEXT_AWARE_TOOL_ROUTING_V2=false` + `CONTEXT_ROUTING_SHADOW=true`; review `tool_decision` JSON logs for `shadow_disagree`  
5. Percentage rollout (ops)  
6. Full release  

## Shadow mode

Implemented in `context_routing_v2.try_context_short_circuit`:

- With **shadow on and V2 off**: classify + structured log; **never** short-circuit (legacy router executes).  
- With **V2 on**: short-circuits as usual (shadow alone is the stage-4 path).  
- Never duplicates external writes.  

Log field: `shadow_mode`, `shadow_disagree` on `ToolDecision`.

## Rollback

1. `CONTEXT_AWARE_TOOL_ROUTING_V2=false` on the deployment.  
2. Optionally enable `CONTEXT_ROUTING_SHADOW=true` to keep disagreement telemetry.  
3. Restart backend workers/API.  
4. Confirm logs show V2 short-circuits skipped.  
5. No Mongo rollback; `schema_version` fields are additive.  

## Release checklist

- [x] Analytical follow-ups reuse active email results without search  
- [x] Calendar / contacts / tasks adapters for list analysis / ordinal selection  
- [x] Correction restore (“I meant the emails”)  
- [x] In-memory email refinement (human / CI / newsletters)  
- [x] Pagination honesty (`total_count` vs shown; “all unread” disclaimer; out-of-range ordinals)  
- [x] Sender select + ambiguity clarification  
- [x] Shadow mode flag + structured JSON `tool_decision` logs  
- [x] Staleness TTL + recent_result_sets eviction; block stale destructive actions  
- [x] Instant kill-switch via env  
- [ ] Percentage rollout / production alerts on pronoun-like Gmail queries  
- [ ] Cross-source actions with linked entities (email → calendar deadline)  
- [ ] Full failure-matrix (timeout / auth expired / malformed payload)  
- [ ] Ambiguity UX for “reply to her” / “delete those” without selection  
- [ ] LinkedIn connector (absent) / bulk task complete / bulk refuse-mail  

## Shipped

- Inventory + ADR + this rollout note  
- ActiveResultSet helpers (adapt existing fields) + `total_count` / `shown_count`  
- Follow-up classifier (retrieval / analysis / refinement / selection / …)  
- Email list analysis, summary, categorisation without new search  
- Email refinement in-memory  
- Calendar list analysis; contact ordinal selection; tasks list adapter  
- Correction restore; LinkedIn isolation (no connector)  
- Pagination honesty + show-more honesty  
- ToolDecision structured JSON logging (`app.automation.tool_decision`)  
- Regression tests (email matrix + calendar + correction + ordinal + shadow + staleness)  

## Backlog (deferred)

- Cross-source action workflows with entity linking  
- Production metrics dashboards / alerts  
- Failure-matrix orchestration tests (8 cases)  
- Broader ambiguity clarification UX  
- LinkedIn / bulk complete / bulk refuse-mail product features  

## Observability (current)

Logger: `app.automation.tool_decision`  
Payload: JSON object with `follow_up_kind`, `active_source`, `result_set_id`,
`selected_tool`, `reason`, `reuse_context`, `shadow_mode`, `shadow_disagree`,
`resolved_refs`.
