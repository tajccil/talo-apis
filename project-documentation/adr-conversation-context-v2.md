# ADR: Conversation Context V2 (Context-Aware Tool Routing)

**Status:** Accepted (foundation)  
**Date:** 2026-07-27  
**Branch:** `feat/e0-chat-quality-and-voice`  
**Flag:** `CONTEXT_AWARE_TOOL_ROUTING_V2`

---

## Context

Follow-ups like “Which ones should I read first?” after an unread-mail list are often treated as fresh Gmail searches, calendar lookups, or a single-message deep-read of the newest remembered email. The master brief asks for deterministic orchestration that reuses structured conversation state across integrations without rewriting connectors or global prompts.

Existing state already covers most of the brief’s model under other names:

- `Conversation.email_context.results` ≈ email active result set  
- `calendar_context.lastEvents` / `last_search_results` / `active_event` ≈ calendar sets + entity  
- `last_contact_results` ≈ contact set  
- `pending_action` / `pending_confirm` ≈ pending actions  

There is no LinkedIn integration in this repo.

---

## Decision

Ship the **smallest safe architecture**:

1. **Feature flag** `CONTEXT_AWARE_TOOL_ROUTING_V2` (env/config). Default **true** once the non-regression suite for this foundation passes; disable instantly via env.
2. **Typed helpers** in `app.automation.context_routing_v2` that *adapt* existing Conversation / calendar_context fields into a versioned ActiveResultSet view (`schema_version: 2`). No Mongo migration required; readers of legacy `{"results":…}` keep working.
3. **Deterministic follow-up classifier** returning one of:  
   `retrieval | analysis | refinement | selection | inspection | action | correction | switch | new`  
   Keyword/structure based; does not change LLM models or sampling.
4. **Short-circuit hooks** in `collect_service._collect_impl` *before* single-email deep-read and before fresh tool detection for analysis/selection/correction when an active result set is sufficient.
5. **Source isolation:** email analysis never consults LinkedIn (absent) or calendar unless the user explicitly switches; calendar/contact analysis uses their own result sets only.
6. **ToolDecision** logging (logger `app.automation.tool_decision`) for dev/test — never user-facing CoT.
7. **Subject-only analysis** for email lists: qualified estimates only; never invent body facts.

### Explicit non-goals (deferred)

- Full router replacement  
- LinkedIn connector / bulk task product surfaces  
- Broad prompt rewrites or connector retrieval changes  
- Full cross-source entity linking (email body → create calendar event)  
- Production percentage-rollout automation / external metrics dashboards  

Shipped in later polish on the same foundation: shadow mode, TTL eviction,
pronoun-action clarification, cross-source clarify stub, soft-fail on
malformed context, and process-local routing metrics.

---

## ActiveResultSet mapping (Python)

```text
email_context (server)     → source=gmail, kind=email_list, items=results
calendar lastEvents        → source=calendar, kind=calendar_event_list
last_search_results        → source=calendar, kind=calendar_event_list
last_contact_results       → source=contacts, kind=contact_list
active_event / last_contact→ activeEntity
pending_action             → pendingAction (existing)
recent_result_sets         → optional bounded history on email_context (v2)
```

Version field: `email_context.schema_version = 2` when V2 enrichers write; absence means legacy.

---

## Routing short-circuit (when flag on)

```text
if correction → restore prior source / refuse wrong-domain tool
if analysis && sufficient active results → analyze without search
if selection && resolvable → select by ordinal/id without search
if inspection of selected with body needed → fetch by stable id (existing deep-read)
else → existing _detect_tool path unchanged
```

---

## Rollback

1. Set `CONTEXT_AWARE_TOOL_ROUTING_V2=false` (or `0` / `off`).  
2. No DB migration rollback; legacy `email_context.results` remains valid.  
3. Auth tokens and connector behaviour unchanged.  

See also `project-documentation/conversation-context-rollout.md`.

---

## Consequences

- Analytical and correction follow-ups become deterministic and testable.  
- Slight increase in orchestration surface area (`context_routing_v2.py` + thin collect hooks).  
- Shadow mode, pronoun-action clarify, soft-fail failure cases, and process-local
  metrics are shipped; full cross-source entity linking and prod dashboards remain backlog.
