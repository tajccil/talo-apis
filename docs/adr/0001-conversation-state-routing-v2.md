# ADR 0001 — ConversationState + context-aware tool routing (V2)

## Status

Accepted (2026-07-28). Implemented behind `CONTEXT_AWARE_TOOL_ROUTING_V2`.

## Context

Multi-turn chat often treated analytical follow-ups (“which should I read first?”)
as fresh Gmail/Calendar searches, discarding the active result list. We needed
shared typed state and routing decisions without rewriting connectors.

## Decision

1. **Typed `ConversationState` v1** (`conversation_state_v1` on `Conversation`)
   dual-written alongside legacy `email_context` / `calendar_context` when the
   flag is on. Flag off = legacy path only.
2. **Orchestration-only routing**: reuse vs fetch-by-id vs new search vs clarify
   vs explicit integration switch. No Gmail/Calendar API shape changes.
3. **Follow-up classifier** (`follow_up_classifier`) with nine intents; rules
   first. `CONTEXT_ROUTING_SHADOW` logs classifier vs legacy without dual
   execution.
4. **Cross-integration workflows are explicit** (e.g. email → calendar seed of
   `create_calendar_event` HITL). No silent source switches.
5. **LinkedIn is not a connector** — LinkedIn rows are Gmail messages with
   category metadata; isolation is filter/refinement, not an API.

## Consequences

- Instant rollback: set `CONTEXT_AWARE_TOOL_ROUTING_V2=false` (no token
  invalidation; schema versioned).
- Observability via `context_metric` / `tool_decision` / `context_routing_shadow`
  log lines (see rollout doc) — not a required Grafana stack.
- Destructive writes must still revalidate entities; recent sets have TTL.
