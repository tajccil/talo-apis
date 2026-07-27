# TALO Conversational Context Inventory

**Repo:** `/home/taj/workspace/cortex/projects/talo/talo-apis`  
**Branch at inventory:** `feat/e0-chat-quality-and-voice` (created from `1-epic-e0-chat-assistant-core` @ `c9c0374`)  
**Note:** Brief path `/home/taj/workspace/talo/talo-apis` was missing; real checkout is under `cortex/projects/talo/talo-apis`. Brief SHAs (`87427d1`, `f08215d`, …) are absent; closest real commits mapped in §0.

---

## 0. Commit SHA mapping (requested vs found)

| Requested SHA | Topic | Status |
|---|---|---|
| `87427d1` | email_context / analytical follow-ups | Not found |
| `f08215d` | unread attention | Not found |
| `bfead0a` | open-from-memory | Not found |
| `5e6eee5` | active_event / reminder | Not found |
| `4d51512` | lastWindow schedule carryover | Not found |
| `a7cd9be` | bulk task complete | Not found |
| `4251bf7` | bulk follow-up refuse-mail | Not found |

Closest real commits:

| Theme | Real SHA | Subject |
|---|---|---|
| email_context + follow-ups | `b10d5df` | fix(assistant): end-to-end Gmail search pipeline |
| unread attention / top-emails | `fc6d846` | fix(gmail): accurate unread/email counts… |
| unread digest | `7926211` | feat(chat): calendar follow-ups… (`read_response.py`) |
| active_event / reminder | `c9c0374` | fix(chat): bind reminder follow-ups… |
| lastWindow | `f994cb2` | Add comprehensive calendar chat automation… |
| pending_action | `a6e68d9` | fix(chat): stabilize routing… |
| domain-priority routing | `7ca0f8e` | feat(chat): domain-priority tool router… |
| turn decision layer | `ef3dfe4` | feat(chat): unified turn decision layer… |
| Gmail read-only / refuse send | `d0459a4` | feat(assistant): executive-assistant polish… |

**Bulk task complete / bulk refuse-mail:** not present as named features. Closest: single-id `tasks_complete_task`; Gmail send → `gmail_read_only`.

---

## 1. Orchestration entry points

| Path | File | Symbol |
|---|---|---|
| `POST /api/automation/collect` | `backend/app/api/automation.py` | `collect` → `collect_service.collect` |
| `POST /api/automation/chat/stream` | same | `stream_reply` |
| `POST /api/automation/execute` | same | also persists `email_context` for Gmail lists |
| Core brain | `backend/app/automation/collect_service.py` | `_collect_impl`, `_detect_tool`, `_email_read_answer` |
| Domain router | `domain_router.py` | `classify` |
| Intent rules | `intent_router.py` | `route` |
| Turn / follow-up | `reasoning.py` | `classify_turn`, `interpret_followup` |
| Email memory | `email_flow.py` | `resolve_referenced_email`, `wants_deep_read` |
| Calendar memory | `calendar_flow.py`, `event_resolution.py` | `lastWindow`, `active_event`, ordinals |
| Trace | `pipeline_trace.py` | `PipelineTrace` |

### `_detect_tool` order (summary)

1. `intent_plan.rank` → clarify_domain  
2. status / connection inquiry  
3. `domain_router` → tasks / contacts / email  
4. knowledge / daily overview / reminder bind  
5. calendar intent → `intent_router` → optional LLM route  

---

## 2. Conversation state (existing “activeResultSet”-like)

| Field / key | Where | Shape |
|---|---|---|
| `Conversation.email_context` | model + collect_service | `{"results":[{message_id,thread_id,subject,from,date},…]}` |
| `calendar_context.active_event` | event_resolution | last touched event |
| `last_search_results` | event_resolution | multi-candidate events |
| `lastEvents` / `lastWindow` | calendar_flow | list cache + schedule window |
| `last_contact` / `last_contact_results` | collect_service | contact disambiguation |
| `pending_action` / `pending_confirm` | Conversation | unfinished write / confirm |
| `preferred_provider` | Conversation | google \| microsoft |

**No** unified `activeResultSet` type, **no** `ToolDecision`, **no** `CONTEXT_AWARE_TOOL_ROUTING_V2` prior to this work. **No LinkedIn connector.**

---

## 3. Integrations / tools (names only)

| Integration | Tools (prefix) | Notes |
|---|---|---|
| Gmail | `gmail_*` search/list/count/read | Read-only; no send |
| Outlook Mail | `outlook_mail_*` | Includes send |
| Google Calendar | `calendar_*` | CRUD + free time |
| Outlook Calendar | `outlook_calendar_*` | Twins + Teams meeting |
| Contacts | `contacts_*` / `outlook_contacts_*` | CRUD |
| Tasks / To Do | `tasks_*` / `microsoft_todo_*` | Single-id complete |
| LinkedIn | — | Absent |

Schemas: `intent_schemas.py`, connectors under `backend/app/integrations/`.

---

## 4. Gap analysis vs master brief

| Desired | Current | Gap |
|---|---|---|
| Unified active result set | Per-domain blobs | Need typed helpers + versioned schema wrapping existing fields |
| Follow-up taxonomy (retrieval/analysis/…) | Fragmented (`classify_turn`, `is_search_refinement`, deep-read) | Need deterministic classifier |
| Analyze list without new search | Deep-read collapses “which ones…first?” to single newest email | Short-circuit analytical path |
| Cross-integration ordinal / correction | Per-domain only | Shared resolver + correction restore |
| ToolDecision logging | PipelineTrace only | Dev/test decision log |
| Feature flag | Absent | `CONTEXT_AWARE_TOOL_ROUTING_V2` |
| LinkedIn / bulk complete | Absent | Backlog |
| Shadow mode / metrics | Absent | Stub in rollout doc |

---

## 5. Relevant tests

- Gmail: `test_gmail_pipeline.py`, `test_gmail_conversation_memory.py`, `test_gmail_query.py`, `test_email_read_response.py`, `test_unread_email_summary.py`, `test_email_count_and_top_listing.py`
- Calendar: `test_event_resolution.py`, `test_active_entity_memory.py`, `test_calendar_followups.py`, `test_collect_flow.py`
- Routing: `test_domain_routing.py`, `test_reasoning.py`, `test_collect_service_context_integration.py`

---

## 6. Prompt locations (routing-related; do not dump)

- `llm_extractor.py` — tool route / extract / follow-up  
- `email_flow.py` — deep-read system  
- `read_response.py` — email digest  
- `chat_reply.py` / `prompt_builder.py` — free-form fallback  

---

*Inventory snapshot for Conversational Context V2 foundation.*
