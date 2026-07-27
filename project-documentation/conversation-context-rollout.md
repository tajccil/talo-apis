# Conversation Context V2 — Rollout

## Feature flag

| Name | Env | Config | Default |
|---|---|---|---|
| Context-aware tool routing V2 | `CONTEXT_AWARE_TOOL_ROUTING_V2` | `Config.CONTEXT_AWARE_TOOL_ROUTING_V2` | `true` (foundation); set `false` to disable instantly |

Tests may force the flag on/off via config dict / env.

## Recommended stages

1. Local unit/orchestration tests (this PR)  
2. CI suite  
3. taj-dev internal  
4. **Shadow mode** (stub — see below)  
5. Percentage rollout (ops)  
6. Full release  

## Shadow mode (stub)

Shadow infrastructure is **not implemented** in this foundation pass.

Intended design when built:

- Run legacy router for real tool execution.  
- Run V2 classifier/decision in parallel without executing its tool call.  
- Log disagreements via `ToolDecision` (`shadow_disagree=true`).  
- Never duplicate external writes.  

Until then, rely on the regression matrix + flag kill-switch.

## Rollback

1. `CONTEXT_AWARE_TOOL_ROUTING_V2=false` on the deployment.  
2. Restart backend workers/API.  
3. Confirm logs show V2 short-circuits skipped.  
4. No Mongo rollback; `schema_version` fields are additive.  

## Shipped in this foundation

- Inventory + ADR + this rollout note  
- ActiveResultSet helpers (adapt existing fields)  
- Follow-up classifier  
- Email list analysis without new search  
- Calendar list analysis (conflicts / “which of these”) without new search  
- Contact ordinal selection isolation  
- Correction: “I meant the emails” restores Gmail context for analysis  
- Misrouting guards (analysis after email ≠ calendar/LinkedIn)  
- ToolDecision logging (dev logger)  
- Regression tests (email analytical matrix + calendar + correction + ordinal + misrouting)  

## Backlog

- Shadow-mode runner + disagreement metrics  
- Full pagination semantics (132 unread vs displayed 8 “all”)  
- Cross-source actions (“add that deadline to calendar”) with linked entities  
- Staleness TTL / recent_result_sets eviction policy beyond bounded list  
- Ambiguity clarification UX for “reply to her” / “delete those”  
- Failure-matrix tests (timeout, auth expired, malformed tool payload)  
- LinkedIn (no connector today)  
- Bulk task complete / bulk refuse-mail product features  
- Production alerts on pronoun-like Gmail queries  

## Observability (current)

Logger: `app.automation.tool_decision`  
Fields: `follow_up_kind`, `active_source`, `result_set_id`, `selected_tool`, `reason`, `reuse_context`.
