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
- [x] Correction restore (“I meant the emails” / recent_result_sets fallback)  
- [x] In-memory email refinement (human / CI / newsletters)  
- [x] Pagination honesty (`total_count` vs shown; “all unread” disclaimer; out-of-range ordinals)  
- [x] Sender select + ambiguity clarification  
- [x] Pronoun/plural action clarify (“reply to her” / “delete those”) when >1 items  
- [x] Cross-source ask clarify (email→calendar deadline) — no invented entities  
- [x] Shadow mode flag + structured JSON `tool_decision` logs  
- [x] Staleness TTL + recent_result_sets eviction; block stale destructive actions  
- [x] Soft-fail on malformed / timeout / auth errors in short-circuit (state preserved)  
- [x] Empty / partial / missing-id / duplicate-id graceful handling  
- [x] Process-local routing metrics + `context_routing_metrics` log lines  
- [x] Instant kill-switch via env  
- [ ] Percentage rollout / production dashboards (ops)  
- [ ] Full entity-linking workflows (email body deadline → create event)  
- [ ] LinkedIn connector (absent by design) / new bulk product features  

## Alert heuristics (log scrape)

Logger: `app.automation.tool_decision`

| Signal | How to spot | Action |
|---|---|---|
| Pronoun-like Gmail search | Legacy path searched while `shadow_disagree=true` and message has her/him/them/those | Keep V2 on; investigate kill-switch |
| “emails you listed” literal search | `selected_tool=gmail_search_messages` + analysis-shaped user text | Confirm V2 flag on |
| Calendar-after-email analysis | `active_source=calendar` right after gmail analysis without explicit switch | Misroute; tighten `_prefer_source_for_analysis` |
| Rising `clarification` | `context_routing_metrics` counter | UX copy / selection hints |
| Rising `failure_soft` | Same metrics line | Check exceptions in API logs |

## Shipped

- Inventory + ADR + this rollout note  
- ActiveResultSet helpers (adapt existing fields) + `total_count` / `shown_count`  
- Follow-up classifier (retrieval / analysis / refinement / selection / …)  
- Email list analysis, summary, categorisation without new search  
- Email refinement in-memory  
- Calendar list analysis; contact ordinal selection; tasks list adapter (`last_incomplete_tasks`)  
- Correction restore; LinkedIn isolation (no connector)  
- Pagination honesty + show-more honesty  
- Ambiguity UX for unresolved pronoun actions; cross-source clarify stub  
- ToolDecision structured JSON logging + process-local counters  
- Regression tests (email matrix + calendar + correction + ordinal + shadow + staleness + failure soft + metrics)  

## Backlog (deferred)

- Full cross-source entity linking (parse deadline from body → create event)  
- Production metrics dashboards / percentage rollout automation  
- LinkedIn / new bulk product surfaces  

## Observability (current)

Logger: `app.automation.tool_decision`  
Payload: JSON object with `follow_up_kind`, `active_source`, `result_set_id`,
`selected_tool`, `reason`, `reuse_context`, `shadow_mode`, `shadow_disagree`,
`resolved_refs`.

Counters (process-local, also logged as `context_routing_metrics`):
`context_reuse`, `clarification`, `correction`, `shadow_disagree`,
`stale_block`, `passthrough`, `failure_soft`.

Python: `context_routing_v2.routing_metrics_snapshot()` /
`reset_routing_metrics()`.
