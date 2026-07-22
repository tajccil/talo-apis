# Architecture — Google Automation Hub

> A map of **how requests flow** through the system and **what tech powers each part**, so you know where to make a change. Scoped to flow + tech stack only. File paths are clickable.

---

## 1. The big picture

This is an AI **executive-assistant** platform. A user connects their Google / Microsoft accounts, then talks to an assistant in natural language ("schedule a meeting with Bob tomorrow at 3", "how many unread emails?", "what's my day look like?"). The assistant interprets intent, calls the right provider API, and — for anything that *writes* — always previews and asks for approval first.

There are **three deployable pieces** in this repo:

| Piece | Path | What it is | Stack |
|-------|------|-----------|-------|
| **Backend** | `backend/` | The product brain — API, AI orchestration, integrations | Flask + MongoDB + Celery + Qdrant + Gemini |
| **Frontend** | `frontend/` | The web UI (dashboard, chat, API explorer) | React 18 + Vite + React Router |
| **MCP server (legacy/standalone)** | `src/` | A separate stdio MCP server for Google Calendar automation. **Not** part of the backend request flow — it's a standalone tool. | Node + TypeScript + `@modelcontextprotocol/sdk` |

> ⚠️ Don't confuse the two "MCP"s. `src/` (TypeScript) is a self-contained MCP server. `backend/app/mcp/` (Python) is an *optional* MCP wrapper around the backend's own tools. The main product is the **backend + frontend**.

---

## 2. Tech stack (backend)

| Concern | Technology | Where |
|---------|-----------|-------|
| Web framework | **Flask 3** (app-factory pattern) | `backend/app/__init__.py` |
| Data store | **MongoDB** via `mongoengine` ODM | `backend/app/models/` |
| Async jobs + streaming | **Celery 5** + **Redis** (broker, result backend, pub/sub for SSE) | `backend/app/tasks/` |
| Vector memory | **Qdrant** | `backend/app/integrations/vector/` |
| LLM | **Google Gemini** — `gemini-2.5-pro` (quality) + a flash model (fast) + `gemini-embedding-001` (embeddings) | `backend/app/automation/llm_extractor.py`, `backend/app/services/embedding_service.py` |
| Auth (app session) | **JWT** in an httpOnly cookie (also accepts `Bearer`) | `backend/app/auth/session.py` |
| Auth (providers) | **OAuth2 + PKCE** (Google & Microsoft Entra) | `backend/app/integrations/*/auth.py` |
| Secrets at rest | **Fernet** encryption (refresh tokens) | `backend/app/integrations/core/crypto.py` |
| Billing | **Stripe** (pluggable, disabled by default) | `backend/app/billing/` |
| Serving | **gunicorn** behind Caddy/Apache | `docker-compose.yml`, `Caddyfile` |

**Runtime topology** (`docker-compose.yml`): `backend` (gunicorn) · `worker` (Celery, LLM/sync jobs) · `beat` (Celery scheduler) · `db` (Mongo) · `redis` · `qdrant` · `frontend` (nginx).

**Resilience convention (important):** every optional backend — Qdrant, Redis, Stripe, Gemini — **degrades gracefully**. If it's down, that feature returns empty/no-op rather than raising into the request. So a broken Qdrant means "no long-term memory," not a 500.

### Decision — document identifiers: MongoDB `ObjectId`, not app-level UUID

Every persisted document keys on MongoDB's native **`ObjectId`**, surfaced in
API responses as a 24-character hex string (`str(self.id)`). This is deliberate
and uniform across `backend/app/models/`, and the OpenAPI spec pins the shape
(`_OBJECT_ID` in `app/api/docs.py`: `pattern ^[0-9a-fA-F]{24}$`), so path params
render and validate consistently.

We considered migrating to application-generated UUIDs and **decided against it**:
`ObjectId` already gives collision-free, roughly time-ordered, index-friendly keys
for free; a migration would touch every model, every `id`/`*_id` field in the API
contract, and every test, for no functional gain and real risk. The one UUID in the
data layer is `ConversationEmbedding.qdrant_point_id` — a *vector-store* identifier
(Qdrant point IDs must be UUID/int), deterministically derived via
`uuid5(conversation_id)`. That is not the document's identity (the row still keys on
`ObjectId`); it is a Qdrant requirement, and the sole intentional exception.

---

## 3. Request flow — the chat/automation loop (the core)

The AI lives in **`backend/app/automation/`**, **not** in `api/chat.py`. `api/chat.py` only persists conversation history and attachments — it does not call the LLM.

**Three entry points** (all in `backend/app/api/automation.py`):

- `POST /api/automation/collect` — one message → one task. Blocking.
- `POST /api/automation/chat/stream` — same, but streams the reply as SSE.
- `POST /api/automation/orchestrate` — one message → **N** ordered tasks.

### Single-task flow (`/collect`)

```mermaid
flowchart TD
    U[User message] --> API["/api/automation/collect<br/>api/automation.py"]
    API --> CS[collect_service.collect<br/>automation/collect_service.py]
    CS --> IR[intent_router.route<br/>rule-based keyword match]
    CS --> LLM[llm_extractor<br/>Gemini picks tool + fills params]
    IR --> PICK{Which tool?}
    LLM --> PICK
    PICK -->|small talk / doc Q| CHAT[chat_reply / attachment_qa<br/>uses context_manager memory]
    PICK -->|needs more info| SLOT[slot_filler / clarifier<br/>asks a question, returns state]
    PICK -->|ready| POLICY[execution_policy.run<br/>automation/execution_policy.py]
    POLICY --> MODE{read or write?}
    MODE -->|read| RUN[tool_registry.run_read<br/>execute now]
    MODE -->|write| PREVIEW[return preview<br/>requires_confirmation]
    PREVIEW -.user approves.-> APPROVE["/approve → execute_write"]
    RUN --> CONN[Connector API call]
    APPROVE --> CONN
    CONN --> RESP[Response to user]
```

**Key stages and where to edit them:**

| Stage | File | Change here when… |
|-------|------|-------------------|
| Turn orchestration | `automation/collect_service.py` (the hub) | Changing overall conversation behavior, memory wiring, follow-ups |
| Intent routing (rules) | `automation/intent_router.py` | Adding/adjusting keyword → tool mappings (works with no LLM) |
| Intent routing (AI) | `automation/llm_extractor.py` | Changing how Gemini picks tools / fills params |
| Slot filling / questions | `automation/slot_filler.py`, `clarifier.py` | Changing what the assistant asks for missing info |
| Destination travel | `automation/destination_travel.py` | "I'm going to X" Places confirm, calendar location attach, travel reply |
| Travel planner (E3) | `travel/travel_planner.py` | Leave-by / traffic / weather composition reused by chat + brief |
| Read/write gate | `automation/execution_policy.py` | The **single** place enforcing "writes need approval" |
| Tool catalog | `automation/tool_registry.py` | Built automatically from connector `CAPABILITIES` — usually you edit the connector, not this |

### Multi-task flow (`/orchestrate`)

For messages naming several actions ("cancel my 3pm and email everyone it's off"):

```mermaid
flowchart LR
    M[Message] --> IA[intent_analyzer<br/>split into N items]
    IA --> TP[task_planner<br/>build tasks]
    TP --> DR[dependency_rules<br/>infer ordering]
    DR --> ENG[engine.advance<br/>run ready batch]
    ENG --> POLL{status done?}
    POLL -->|no| CONT["/orchestrate/&lt;id&gt;/continue<br/>(client polls)"]
    CONT --> ENG
    POLL -->|sensitive task| CONFIRM["/confirm or /provide<br/>pause for user"]
```

Lives in `backend/app/automation/orchestrator/` (`intent_analyzer`, `task_planner`, `dependency_rules`, `engine`). The engine runs independent tasks concurrently on a small thread pool and pauses sensitive ones for confirmation. It's **poll-driven**, not a long-lived connection.

### Async / streaming path

`/chat/stream` and `/collect/async` offload the blocking Gemini call onto a **Celery worker** (`tasks/llm_tasks.py`), relaying progress over **Redis pub/sub** as Server-Sent Events (`tasks/events.py`). If Redis/queue is down, it runs **inline** in the web worker instead — same result, same event shape.

---

## 4. Request flow — how a tool actually calls a provider

Every tool call funnels through the **connector framework** in `backend/app/integrations/`. This is provider-neutral: a generic core owns auth/permissions/dispatch/audit; per-provider packages supply concrete connectors.

```mermaid
flowchart TD
    T[execution_policy.run] --> REG[core.registry.get_connector<br/>&quot;gmail&quot;, user]
    REG --> BC[BaseConnector.execute_read_action]
    BC --> PERM[permission_policy<br/>connected? has scope?]
    PERM --> TOK[token_manager.get_access_token]
    TOK --> TS[token_service.get_valid_access_token]
    TS --> EXP{expired?}
    EXP -->|yes| LOCK[token_lock: one worker refreshes<br/>Fernet-decrypt refresh token → provider]
    EXP -->|no| USE
    LOCK --> USE[valid access token]
    USE --> CALL[Google discovery client<br/>or Microsoft GraphClient]
    CALL --> AUDIT[audit_service.record<br/>redacted]
    AUDIT --> R[Result]
```

**The layering (what depends on what):**

```
API / automation / MCP / sync
        │  (all resolve connectors through…)
   core/registry.py  ── merges google/registry.py + microsoft/registry.py
        │
   core/base_connector.py  ── BaseConnector + GoogleConnector
        ├── core/permission_policy.py   (connected? scopes? → typed errors w/ HTTP codes)
        ├── core/token_manager.py  →  token_service.py  →  token_repository.py + token_lock.py + crypto.py
        ├── core/audit_service.py       (redacted AuditLog)
        └── core/scope_registry.py      (catalog of connectable services + OAuth scopes)
```

**Provider connectors** (each declares a `CAPABILITIES` list of `read_`/`preview_`/`execute_` actions):

- **Google** (`integrations/google/`): `gmail, contacts, calendar, tasks, meet` (OAuth) + `maps, weather, travel` (API-key, no OAuth). Subclass `GoogleConnector`, use `googleapiclient`.
- **Microsoft** (`integrations/microsoft/`): `outlook_calendar, outlook_mail, outlook_contacts, microsoft_todo, onenote, microsoft_teams`. All route HTTP through `graph_client.py` (`GraphClient` with a shared circuit breaker).

> **To add a new capability:** add a `read_<action>` / `preview_<action>` / `execute_<action>` method + a `CAPABILITIES` entry on the relevant connector. The tool registry, the REST API, and the MCP server all pick it up automatically. To add a whole new **provider service**, also register it in that provider's `registry.py` and `core/scope_registry.py`.

**Write safety:** writes split into `prepare_write_action` (preview) and `execute_approved_action` (needs `confirmed=True`). This is enforced once in `execution_policy.py` and honored identically by REST, orchestrator, and MCP.

---

## 5. Supporting subsystems (background / on-demand)

```mermaid
flowchart LR
    subgraph OnRequest[On request]
      BRIEF[Daily Brief<br/>brief/] --> SUGG[Suggestion engine<br/>automation/suggestion_rules/]
      MEM[Memory & knowledge<br/>services/ + Qdrant]
    end
    subgraph Background[Celery workers]
      SYNC[Knowledge sync<br/>integrations/sync/ + tasks/sync_tasks.py]
      LLMJOB[LLM jobs<br/>tasks/llm_tasks.py]
      BEATSCHED[Beat scheduler<br/>enqueue_due_syncs]
    end
    BEATSCHED --> SYNC
    SYNC --> MEM
    BRIEF --> PUSH[Push notifications<br/>push/]
```

| Subsystem | Path | Purpose / trigger |
|-----------|------|-------------------|
| **Daily Brief** | `app/brief/` | `GET /api/brief` fans out section builders (calendar, email, tasks, reminders, summary) on a thread pool with per-section timeouts; every section is best-effort. |
| **Suggestion engine** | `app/automation/suggestion_engine.py` + `suggestion_rules/` | `GET /api/suggestions` builds the brief, runs each plugin rule, AI-ranks candidates (`suggestion_ai.py`), picks a winner. Add a rule = one file + one line in `suggestion_rules/__init__.py`. |
| **Memory / knowledge / context** | `app/services/` | `context_manager.py` is the *only* place long-term memory touches chat (conversational fallback, never tool-routing). Embeddings (`embedding_service`) → Qdrant (`vector_search_service`). Knowledge ingest is two-phase: persist (no LLM) then enrich (LLM + embed + entity graph). |
| **Celery tasks** | `app/tasks/` | `celery_app.py` (app + queues `llm`/`sync`/`default` + Beat schedule). `queue.py`/`llm_tasks.py` = interactive LLM offload. `sync_queue.py`/`sync_tasks.py` = background mailbox/calendar polling (gated by `KNOWLEDGE_SYNC_ENABLED`). |
| **Knowledge sync** | `app/integrations/sync/` | `discovery.py` finds eligible connected sources; `delta_driver.py` advances each (Microsoft `/delta` or connector-custom paging), feeding the knowledge base. |
| **Billing** | `app/billing/` | Day-7 paywall decision + Stripe (pluggable, `DisabledStripeClient` by default → 503, webhooks idempotent via `WebhookEvent`). |
| **Push** | `app/push/` | `send_push_if_enabled` — 2/day cap, quiet hours, best-effort. Called from the brief. |
| **Internal MCP** | `app/mcp/` | Optional stdio MCP (`GOOGLE_MCP_ENABLED`) exposing the same `tool_registry` tools with the same confirmation gates. |
| **Voice** | `app/integrations/voice/` | Pluggable STT/TTS provider (`VOICE_PROVIDER`, default `stub`). |

---

## 6. Frontend

React 18 + Vite SPA (`frontend/src/`). Talks to the backend via `frontend/src/api/client.ts` (session cookie). Routes (`App.tsx`):

- `/` → `Landing.tsx`
- `/dashboard` → `Dashboard.tsx` (connections, brief, memory)
- `/automation` → `AutomationChat.tsx` — the main assistant chat (drives `/collect`, `/chat/stream`, `/orchestrate`)
- `/explorer` → `ApiExplorer.tsx`

---

## 7. Where to start for a change

| I want to… | Start in |
|------------|----------|
| Change what the assistant *says* / conversation logic | `backend/app/automation/collect_service.py` |
| Add/adjust keyword routing | `backend/app/automation/intent_router.py` |
| Change how the LLM picks tools | `backend/app/automation/llm_extractor.py` |
| Add a new provider action (e.g. new Gmail op) | the connector in `backend/app/integrations/google/` or `microsoft/` |
| Add a new connected service | provider `registry.py` + `core/scope_registry.py` |
| Change write-approval behavior | `backend/app/automation/execution_policy.py` |
| Change the daily brief | `backend/app/brief/` |
| Add a suggestion | `backend/app/automation/suggestion_rules/` |
| Add/change an HTTP endpoint | `backend/app/api/` (+ register the blueprint in `backend/app/__init__.py`) |
| Change background sync | `backend/app/integrations/sync/` + `backend/app/tasks/sync_tasks.py` |
| Add a data model | `backend/app/models/` |
| Change the chat UI | `frontend/src/pages/AutomationChat.tsx` |

**Feature flags** live in `backend/app/config.py`: `GOOGLE_AUTOMATION_ENABLED`, `LLM_ASSIST_ENABLED`, `QUEUE_ENABLED`, `MEMORY_RETRIEVAL_ENABLED`, `KNOWLEDGE_SYNC_ENABLED`, `PUSH_ENABLED`, `PAYWALL_*`, `GOOGLE_MCP_ENABLED`, `VOICE_PROVIDER`.
