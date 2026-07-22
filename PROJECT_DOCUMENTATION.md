# PROJECT_DOCUMENTATION.md — Master Reference

> **Single source of truth** for this repository. It is written to match the
> **actual code** (audited 2026-07-22). Where older docs disagree with the code,
> the **code wins** and this document follows the code.
>
> Companion docs (kept, not superseded): `ARCHITECTURE.md` (request-flow + stack),
> `API_DOCUMENTATION.md` (endpoint-by-endpoint frontend guide), `README.md`
> (setup), `docs/chat-conversation-engine.md` (E0 internals), `docs/epics/`,
> `docs/solutions/`, `docs/flowcharts/`. **`docs/tickets.md` is stale** (marks
> E4–E8 not-started) — ignore its status column.

---

## Table of contents
1. Project Overview
2. System Architecture
3. Current Repository Structure
4. Complete Feature Documentation
5. Project Development Philosophy
6. Root Cause Analysis Process
7. Debugging Methodology
8. Validation Checklist
9. Edge Case Documentation
10. Test Case Documentation
11. Parameter Validation
12. Error Handling Standards
13. Coding Standards
14. AI Assistant Behaviour
15. Epic Documentation (E0–E8)
16. Epic Dependency Graph
17. Branch Strategy
18. Documentation Update Policy
19. Future Roadmap
20. Repository Audit Method

---

## 1. Project Overview

### In plain English
This is an **AI executive-assistant** (internal name **"Talo" / "Google Automation Hub"**).
A user connects their Google and/or Microsoft accounts and then just *talks* to
the assistant: *"schedule a meeting with Bob tomorrow at 3", "how many unread
emails?", "what's my day look like?", "add Rizwan to that meeting", "what are
my kid's school term dates?"*. The assistant understands the request, reads or
acts on the right service, and **always previews and asks for approval before it
changes anything** (sends mail, creates/edits/deletes events, contacts, tasks).
It also gives a personalised **daily brief**, proactive **suggestions**, keeps a
**memory** of what matters, and logs every action it takes for **transparency**.

**End goal:** a trustworthy, conversation-first assistant for busy people/parents
that unifies Google + Microsoft productivity behind one natural-language surface,
never acts destructively without consent, and degrades gracefully when any
third-party service is down.

**Main problems it solves:** (1) juggling calendars/mail/tasks/contacts across
two providers; (2) the friction of app-switching for routine actions; (3) safe
automation (no silent writes); (4) proactive help (brief, suggestions, reminders)
personalised to the household.

**Overall user workflow:** sign in → connect services (incremental OAuth, each
service asks only for its own scopes) → chat (single or multi-step requests) →
approve any write → see it in the activity log; each morning, open the daily
brief; act on suggestions.

### Technically
- **Backend** (`backend/`, Flask 3, app-factory): API, AI orchestration, provider
  integrations, memory, background jobs.
- **Frontend** (`frontend/`, React 18 + Vite SPA): landing, dashboard
  (connections/brief/memory), automation chat, API explorer.
- **Standalone MCP** (`src/`, TypeScript): a self-contained Calendar-automation MCP
  server from the project's origin — **not** in the backend request path.
- **LLM:** Google **Gemini** via raw REST — `gemini-2.5-pro` (vision/heavy
  reasoning), a fast flash model (interactive structured calls),
  `gemini-embedding-001` (768-dim embeddings). All LLM use is gated by
  `LLM_ASSIST_ENABLED`; **every LLM path has a deterministic fallback**, so the
  product works (with reduced smarts) even with no API key.
- **Data:** MongoDB (mongoengine ODM); Qdrant for vector memory; Redis + Celery
  for async/streaming; Fernet-encrypted OAuth refresh tokens at rest.
- **Auth:** app session = short HS256 JWT in an httpOnly cookie (also accepts
  `Authorization: Bearer`); providers via OAuth2 + PKCE (Google, Microsoft Entra)
  and Apple Sign-In.
- **Why this architecture:** a **provider-neutral connector framework** (generic
  core + per-provider packages) means new services/capabilities are added by
  declaring a `CAPABILITIES` entry — and the tool registry, REST API, and MCP
  server all pick it up automatically. A **single write-approval gate**
  (`execution_policy`) guarantees the "nothing writes without consent" invariant
  in one place. **Graceful degradation** is a hard convention: Qdrant/Redis/
  Stripe/Gemini down → that feature no-ops, never a 500.

---

## 2. System Architecture

### 2.1 Deployables & runtime topology
| Piece | Path | Stack |
|---|---|---|
| Backend (the brain) | `backend/` | Flask 3 + MongoDB + Celery + Qdrant + Gemini |
| Frontend (web UI) | `frontend/` | React 18 + Vite + React Router |
| Standalone MCP (legacy) | `src/` | Node + TypeScript + `@modelcontextprotocol/sdk` |

`docker-compose.yml` services: `backend` (gunicorn) · `worker` (Celery: llm/sync
jobs) · `beat` (Celery scheduler) · `db` (Mongo) · `redis` · `qdrant` ·
`frontend` (nginx), behind Caddy/Apache.

### 2.2 Component map
- **Frontend** — SPA (`frontend/src/`), talks to the backend via
  `api/client.ts` (session cookie); main screen is `AutomationChat.tsx` driving
  `/collect`, `/chat/stream`, `/orchestrate`.
- **Backend API layer** — `backend/app/api/*` blueprints (there is **no** separate
  `routes/`; `api/` *is* the routes layer) + `backend/app/auth/` (auth + OAuth).
- **Automation / Conversation engine** — `backend/app/automation/` (the AI lives
  here, **not** in `api/chat.py`). Turn hub = `collect_service.py`.
- **Multi-step orchestrator** — `backend/app/automation/orchestrator/`
  (`intent_analyzer` → `task_planner` → `dependency_rules` → `engine`). This is
  the closest thing to "A2A" in the repo; there is **no** formal agent-to-agent
  protocol.
- **Memory** — `backend/app/services/` (`context_manager` is the *only* place
  long-term memory touches chat) + embeddings (`embedding_service`) → Qdrant
  (`integrations/vector/`). Two-phase knowledge ingest: persist (no LLM) then
  enrich (LLM + embed + entity graph).
- **Database** — MongoDB via mongoengine (`backend/app/models/`, ~36 documents).
  Documents key on MongoDB `ObjectId` (24-hex string in the API) — deliberate,
  uniform.
- **OAuth / provider auth** — `integrations/core/` (token_manager → token_service
  → token_repository + token_lock + crypto) + per-provider `auth.py`.
- **Google integrations** — `integrations/google/`: `gmail, contacts, calendar,
  tasks, meet` (OAuth) + `maps, weather, travel` (API-key).
- **Microsoft integrations** — `integrations/microsoft/`: `outlook_calendar,
  outlook_mail, outlook_contacts, microsoft_todo, onenote, microsoft_teams` — all
  through `graph_client.py` (shared circuit breaker).
- **MCP** — `backend/app/mcp/` optional stdio server (`GOOGLE_MCP_ENABLED`),
  exposes the same `tool_registry` tools with the same approval gates.
- **A2A** — not implemented.
- **LLM layer** — `automation/llm_extractor.py` (NL→tool/params), `reasoning.py`,
  `chat_reply.py`, `knowledge_reply.py`, `vision.py`, `domain_router.py`,
  `intent_router.py`; embeddings + summaries in `services/`.
- **Scheduling / background** — `tasks/` (Celery app, queues `llm`/`sync`/
  `default`, Beat schedule); `integrations/sync/` (knowledge sync);
  `services/freshness_service.py`, `services/post_turn_service.py`.
- **Notifications** — `push/` (FCM/APNs, 2/day cap + quiet hours; delivery client
  is a credential-gated stub).
- **File storage** — chat attachments on local disk (`CHAT_UPLOAD_DIR`, default
  `backend/uploads/chat_attachments`, 10 MB cap).
- **Authorization** — `integrations/core/permission_policy.py` (connected? has
  scope? → typed `IntegrationError`/`UpstreamServiceError` with HTTP codes); all
  data is user-scoped.

### 2.3 Request flow — chat/automation (the core)
```mermaid
flowchart TD
  U[User message] --> API["/api/automation/collect (api/automation.py)"]
  API --> CS[collect_service.collect]
  CS --> ROUTE{routing}
  ROUTE --> DOM[domain_router.classify\ncontacts / email / calendar / …]
  ROUTE --> IR[intent_router (keywords)]
  ROUTE --> LLM[llm_extractor (Gemini)]
  DOM & IR & LLM --> PICK{tool?}
  PICK -->|small talk / doc Q| CHAT[chat_reply / attachment_qa]
  PICK -->|needs info| SLOT[slot_filler / clarifier → ask, return state]
  PICK -->|ready| POLICY[execution_policy.run]
  POLICY --> MODE{read or write?}
  MODE -->|read| RUN[tool_registry.run_read → execute now]
  MODE -->|write, connected| EXEC[execute inline, return summary+success card]
  MODE -->|write, not connected| PREVIEW[preview → /approve → execute]
  RUN & EXEC & PREVIEW --> CONN[Connector → provider API]
  CONN --> RESP[Response + activity log]
```
Entry points (all in `api/automation.py`): `POST /collect` (blocking), `POST
/chat/stream` (SSE), `POST /orchestrate` (N ordered tasks), plus `/execute` and
`/approve`. Async offloads the Gemini call to a Celery worker and relays SSE over
Redis; if Redis is down it runs inline (same event shape).

### 2.4 Execution flow — a tool calls a provider
```
execution_policy.run
  → core.registry.get_connector("gmail", user)
  → BaseConnector.execute_read/prepare_write/execute_approved
  → permission_policy (connected? scope?)
  → token_manager → token_service (refresh under token_lock, Fernet-decrypt)
  → Google discovery client OR Microsoft GraphClient
  → audit_service.record (redacted)
  → result
```
**Write safety:** writes split into `prepare_write_action` (preview) and
`execute_approved_action` (`confirmed=True`), enforced once in
`execution_policy.py` and honoured identically by REST, orchestrator, and MCP.

### 2.5 Conversation flow (context across turns)
`state.calendar_context` (client-carried) **plus** server-side persistence on the
`Conversation` document (`calendar_context`, `email_context`, `pending_action`,
`pending_confirm`, `preferred_provider`) so follow-ups survive a dropped `state`.
`domain_router` establishes domain priority (Contacts/Email pre-empt Calendar);
`_detect_tool` order: knowledge → status_check → daily_overview →
connection_status → **domain_router** → calendar classifier → keyword router → LLM.

### 2.6 Dependency flow (layering)
```
api / automation / mcp / sync  ──resolve connectors through──▶ integrations/core/registry
                                                                     │
                                             core/base_connector (BaseConnector, GoogleConnector, MicrosoftConnector)
                                                 ├── permission_policy   (authz → typed errors)
                                                 ├── token_manager → token_service → repository + lock + crypto
                                                 ├── audit_service       (redacted AuditLog)
                                                 └── scope_registry      (services + OAuth scopes)
```

---

## 3. Current Repository Structure

Top level: `backend/`, `frontend/`, `src/` (TS MCP), `docs/`, `scripts/`,
`postman/`, compose files, and the doc set (`ARCHITECTURE.md`,
`API_DOCUMENTATION.md`, `README.md`, this file).

`backend/app/` folders and responsibilities:
| Folder | Responsibility |
|---|---|
| `api/` | HTTP blueprints (the routes layer). One module per domain (auth via `auth/`, `automation`, `chat`, `connections`, `brief`, `calendar`, `suggestions`, `activity`, `audit`, `memory`, `profile`, `family_members`, `weather`, `maps`, `location`, `term_dates`, `voice`, `push`, `billing`, `jobs`, + dev-only `docs`/`dev`). `params.py` = shared request-param parsing. |
| `auth/` | App session/JWT (`session.py`), OAuth + password auth (`routes.py`), Apple token verify (`apple_auth.py`), password hashing + HIBP (`password_service.py`), SPA redirect allow-list (`client_redirect.py`). |
| `automation/` | The assistant brain — routing, LLM extraction, chat reply, domain flows (calendar/email/contacts), confirmation, execution policy, memory/knowledge, suggestion engine, workflows. Sub-packages `orchestrator/` (multi-task) and `suggestion_rules/` (pluggable rules). |
| `integrations/` | Provider connectors + OAuth/token infra. `core/` (base connector, registry, permission_policy, token_*, crypto, scope_registry, circuit_breaker, audit_service), `google/`, `microsoft/`, `sync/` (knowledge delta driver + discovery), `vector/` (Qdrant), `voice/` (STT/TTS provider). |
| `models/` | MongoEngine documents (users/accounts, chat/memory, knowledge graph, automation/audit, billing, push, term/brief). |
| `services/` | Cross-cutting business logic (memory, knowledge ingest/retrieval, entity resolution, context, profile, family, erasure, freshness, post-turn, sender resolution, embeddings, summaries). |
| `mcp/` | Optional stdio MCP server + per-domain tool specs (`mcp/tools/`). |
| `tasks/` | Celery app + LLM-offload queue + SSE event relay + knowledge-sync scheduling. |
| `brief/` | Daily Brief service + `brief/sections/`. |
| `calendar/` | Multi-provider calendar aggregator (unified events feed). |
| `travel/` | Travel planner (leave-by time to next location event). |
| `push/` | Push service + client. |
| `billing/` | Stripe billing + day-7 paywall decision. |

> The prompt's assumed `routes/`, `query_pipeline/`, `tools/`, `providers/`,
> `memory/` folders **do not exist** as such: `api/` is routes; the
> query/tool/orchestration pipeline lives in `automation/`; providers live in
> `integrations/`; memory lives in `services/` + `integrations/vector/`.

---

## 4. Complete Feature Documentation

For each feature: **purpose · how it works · files · request/response · edge cases
· limitations · future**. (Epic-level detail in §15; per-endpoint contracts in
`API_DOCUMENTATION.md`.)

### 4.1 Natural-language chat & tool execution (E0)
- **Purpose:** one conversational surface over all connected services.
- **How:** `collect_service.collect()` → routing (`domain_router` →
  `intent_router` → `llm_extractor`) → slot-filling (`slot_filler`/`clarifier`)
  → `execution_policy` read/write gate → connector. Reads execute now; writes
  execute inline when the service is connected (returning a `summary` + `success`
  card) else return a preview for `/approve`.
- **Files:** `automation/*` (see §15 E0).
- **Request:** `POST /api/automation/collect {message, state, conversation_id}`.
- **Response:** `matched`, `tool`, `collected`, `complete`, `questions`, `reply`,
  `executed`, `summary`/`success`, `result`, `state`.
- **Edge cases:** missing fields → ask; ambiguous provider (both connected) →
  `clarify_provider`; interruptions → pending action stashed; cancellations →
  teardown; correction/selection replies interpreted (not searched literally).
- **Limitations:** Gmail is **read-only by design** (send via Outlook only);
  remembered-*contact* follow-ups pending (Phase 2, §19).

### 4.2 Contacts (list / search / create / update / delete)
- **Purpose:** manage the real address book across Google + Outlook.
- **How:** `domain_router` routes Contacts intents; `_gather_contacts` reads only
  the address books (never email senders/attendees), filters automated/no-reply/
  calendar-resource addresses, de-dupes by email; `extract_person_query` pulls the
  name/email/phone from a sentence; update/delete resolve the named contact and
  execute on its own provider. Outlook Graph `update_contact`/`delete_contact`
  added for parity with Google People.
- **Files:** `automation/domain_router.py`, `automation/collect_service.py`
  (`_route_contact_tool`, `_gather_contacts`, `_contacts_*_answer`,
  `_contact_write_answer`), `slot_filler.extract_person_query`,
  `integrations/google/contacts_connector.py`,
  `integrations/microsoft/outlook_contacts_connector.py`,
  `services/sender_resolution_service.py`.
- **Response:** `reply` ∈ `contacts_list`/`contacts_search`/`contacts_write` with
  `result.contacts:[{name,email,phone}]`.
- **Edge cases:** no match → "searched by name/email/phone"; multi-match →
  disambiguate; automated addresses excluded; no email fabrication.
- **Limitations:** contact delete executes on a confident single match (no yes/no
  confirm turn yet); field parsing covers email/phone/name.

### 4.3 Calendar create / update / cancel + follow-ups
- **Purpose:** book, edit, and cancel events conversationally.
- **How:** `calendar_flow` classifies; `event_resolution` resolves "it"/"that
  meeting" from memory; follow-ups (`add/remove/move/cancel`) update the
  remembered event (persisted server-side) on its own provider; before/after
  **change summary** (`action_summary`) reports only changed fields with
  offset-aware times; read-only questions ("what changed?", "show the event")
  never invoke update; proactive conflict/duplicate/unusual-hour checks
  (`conflict_check`); free-time suggestions (`free_time`).
- **Files:** `automation/calendar_flow.py`, `event_resolution.py`,
  `action_summary.py`, `conflict_check.py`, `free_time.py`, `collect_service.py`;
  connectors `google/calendar_connector.py`, `microsoft/outlook_calendar_connector.py`,
  `google/meet_connector.py`.
- **Edge cases:** recurring-delete scope prompt; past/inverted-time validation;
  attendee name→email resolution with confirm; single confident match auto-adds.

### 4.4 Email (read/search/unread/count; Outlook send)
- **Purpose:** read/search mail; send via Outlook.
- **How:** `gmail_query` compiles NL → Gmail operators; `email_flow` deep-reads &
  summarises; Gmail is read-only (send routes to Outlook or returns a read-only
  message). Provider chosen via `preferred_provider`/cues.
- **Files:** `automation/gmail_query.py`, `email_flow.py`, connectors.

### 4.5 Daily Brief (E3), Suggestions (E4), Activity Log (E5), Voice (E6),
Term dates (E8), Push/Billing (E7), Profiles/Erasure (E2), Auth/Calendar (E1) —
see §15 for full per-epic documentation (purpose, files, endpoints, status).

### 4.6 Memory & knowledge
- **Purpose:** long-term recall + cross-app knowledge graph.
- **How:** `context_manager` injects memory into chat *only* as a conversational
  fallback (never tool-routing). Knowledge sync (`integrations/sync/`) is two-phase
  (persist then enrich) and gated by `KNOWLEDGE_SYNC_ENABLED`. Embeddings → Qdrant.
  `Person` graph materialises contacts/attendees/senders (`entity_linking_service`).
- **Files:** `services/*`, `integrations/vector/`, `models/knowledge_item.py`,
  `person.py`, `entity_link.py`, `conversation_embedding.py`, `user_memory.py`.

---

## 5. Project Development Philosophy

The standard process for **every** change in this repo (this is how the codebase
has been maintained and must continue):

1. **Understand the requirement** — restate it; identify the concrete acceptance behaviour.
2. **Explore the existing code** — find the modules already responsible; never assume names/behaviour.
3. **Find related modules & dependencies** — routing, connectors, services, models, tests.
4. **Trace the execution path** — from the endpoint through `collect_service`/`execution_policy` to the connector.
5. **Understand current behaviour** — reproduce it (a throwaway script or a focused test) before changing.
6. **Identify the root cause** — not the symptom (see §6).
7. **Identify side effects & regression impact** — what else routes through the code you're touching.
8. **Plan minimal, reusable changes** — prefer a shared-pipeline fix over per-case keyword hacks; reuse existing helpers.
9. **Validate the architecture** — does the change respect the write-approval gate, graceful degradation, provider-neutrality, deterministic fallback?
10. **Implement** the smallest change that fixes the root cause.
11. **Test** — unit + integration + the specific conversation(s); **run the full backend suite**.
12. **Verify APIs / integration** — Swagger (`/api/docs`), the affected endpoints, both providers where relevant.
13. **Review edge cases** (see §9) and **regression impact**.
14. **Update documentation** (see §18) — including this file.
15. **Only then commit/merge** (see §17).

Principles: **code is the source of truth**; **no keyword hacks** where a shared
fix belongs; **no hardcoding**; **degrade gracefully**; **never write without
consent**; **deterministic fallback for every LLM path**.

---

## 6. Root Cause Analysis Process

Always analyse before changing. Steps:
1. **Problem identification** — exact input, expected vs actual output.
2. **Reproduce** — deterministic repro (LLM off in tests) so behaviour is stable.
3. **Log analysis** — read existing logs; add temporary structured logs if needed.
4. **Request tracing** — endpoint → blueprint → service; confirm which path runs.
5. **Execution / call-graph tracing** — step through `_detect_tool` → route →
   `execution_policy` → connector; identify the exact decision point.
6. **Dependency inspection** — what shared function/router is involved; who else calls it.
7. **Data-flow analysis** — how the value is transformed (extraction → compile → payload).
8. **State-transition analysis** — conversation `state`/`calendar_context`/pending-* across turns.
9. **Token flow** — OAuth token retrieval/refresh (`token_service`, `token_lock`) if auth-related.
10. **DB / API / LLM / provider verification** — check the stored document, the real API response, the LLM output, the connector behaviour independently.
11. **Regression identification** — which tests/behaviours depend on the current code.
12. **Architecture impact** — does the fix belong in the shared pipeline?
13. **Confirm the root cause** — state it in one sentence, grounded in the trace.
14. **Enumerate solutions + trade-offs**, pick the one that fixes the cause with least blast radius.
15. **Validate** with tests; **run full regression**; **update docs**.

Rule: **understand WHY before changing WHAT.** Never patch a symptom.

---

## 7. Debugging Methodology

- **Reproduce first**, deterministically (tests run with `LLM_ASSIST_ENABLED=False`).
- **Read logs**, then **add temporary logs** at the decision points (routing,
  resolution, execution), remove them after.
- **Trace execution** with a throwaway script exercising `collect_service.collect`
  or the specific helper.
- **Inspect state** — `state`, `calendar_context`, `pending_*`, `preferred_provider`.
- **Check memory / cache** — Qdrant retrieval, `brief_cache`, conversation summary.
- **Check tokens** — expiry, refresh under `token_lock`, Fernet decrypt.
- **Check API responses** — hit the connector read directly; compare to what the flow received.
- **Check provider behaviour** — Google discovery vs Microsoft Graph shapes differ; normalise.
- **Check async** — Celery vs inline path (`QUEUE_ENABLED`), SSE relay, retries,
  circuit breaker, timeouts, fallback-to-inline.
- **Check concurrency / races** — token refresh lock, one-worker-refreshes, idempotency.
- Never change code you haven't traced.

---

## 8. Validation Checklist (before every commit)
- [ ] Architecture reviewed (write-gate, graceful degradation, provider-neutrality respected)
- [ ] Dependencies checked; no duplicate logic; reused existing helpers
- [ ] No hardcoding; configuration via `config.py`/env
- [ ] Deterministic fallback intact for any LLM path
- [ ] Unit + integration tests added/updated
- [ ] **Full backend suite passing** (`pytest`)
- [ ] Affected APIs tested (Swagger `/api/docs`, both providers if relevant)
- [ ] OAuth path unaffected / tested if touched
- [ ] Conversation flows tested (single + follow-up + interruption)
- [ ] Regression impact reviewed
- [ ] Edge cases covered (§9)
- [ ] Error handling verified (typed errors, user-friendly messages)
- [ ] Security reviewed (user-scoping, token handling, no secret leakage)
- [ ] Performance considered (timeouts, parallel sections, no N+1 to providers)
- [ ] Documentation updated (§18) incl. this file

---

## 9. Edge Case Documentation

Discover edge cases by asking, for each change, "what if the input/state/provider
is abnormal?" The recurring classes in this codebase:

- **Input:** missing required params (→ ask, don't fail); empty/whitespace
  message; very large payload (10 MB attachment cap); ambiguous prompt (→ clarify,
  minimally); literal sentence mis-read as an entity (→ `extract_person_query`).
- **Duplicate / idempotency:** duplicate requests; Stripe webhook replays
  (`WebhookEvent`); retried write could double-create (documented gap).
- **Auth / tokens:** expired access token (refresh under lock); invalid/expired
  OAuth; missing connected account (→ typed `not_connected`); permission denied
  (elevated scope missing → typed error).
- **Providers:** provider API failure (`UpstreamServiceError`, circuit breaker,
  one retry); rate limiting; Google vs Microsoft shape differences.
- **Concurrency:** multiple workers refreshing a token (`token_lock`); async vs
  inline path; Redis down → inline fallback.
- **User data:** missing profile/household; partial family data.
- **Conversation:** interruptions (pending action stashed + auto-resume);
  confirmation loops; cancellation mid-flow; provider switching mid-conversation
  (both connected); correction ("I said Jagan") vs new intent.
- **Calendar specifics:** multiple calendars; timezone (offset-aware formatting —
  never re-parse a display string); recurring events (scope prompt); conflicting/
  back-to-back schedules; past/inverted times.
- **Graceful degradation:** Qdrant/Redis/Stripe/Gemini down → feature no-ops.

---

## 10. Test Case Documentation

Tests live in `backend/tests/` (full suite: **1807 passed, 1 skipped**). For each
feature cover:
- **Happy path** — the primary conversation/endpoint success.
- **Negative** — missing/invalid params, unknown entity, not-connected service.
- **Boundary** — empty, max payload, single vs multiple matches, 0 results.
- **Validation** — type/format (email, phone, datetime), required vs optional.
- **Permission** — user-scoping, missing scope, disconnected provider.
- **OAuth** — token exchange / refresh / expiry (mocked).
- **Provider parity** — Google *and* Microsoft twin behave the same.
- **Conversation** — follow-ups, interruptions, corrections, confirmations,
  provider persistence.
- **Regression** — the full suite must stay green after any change.
- **Performance / failure recovery** — timeouts, upstream failure → graceful
  message, inline fallback when queue down.

Conventions: deterministic paths (LLM off) via `TestConfig`; in-memory Mongo
(`mongomock`); connectors monkeypatched; write execution captured via
`execution_policy.run`. Representative suites: `test_domain_routing.py`,
`test_list_contacts.py`, `test_calendar_followups.py`,
`test_calendar_change_summary.py`, `test_read_query_routing.py`,
`test_attendee_*`, `test_reasoning.py`, `test_execution_pipeline.py`,
plus per-epic suites (brief, suggestions, activity, voice, push, billing, term
dates, profiles/erasure).

---

## 11. Parameter Validation

- **Required vs optional** declared per intent in `automation/intent_schemas.py`
  (fields + requirements); per capability in each connector's `CAPABILITIES`.
- **Defaults** — sensible provider defaults (e.g. `calendar_id="primary"`,
  duration → end time); server timezone (`DEFAULT_TIMEZONE`) unless the client
  sends its IANA zone.
- **Validation order:** parse/coerce (`slot_filler`/`_coerce`) → schema
  completeness (`is_complete`/`questions_for`) → business/time-sanity
  (`calendar_time_errors`, conflict check) → provider/authz (`permission_policy`)
  → confirmation (writes) → execute.
- **Type checking / coercion** — dates/times/durations/emails/phones normalised in
  `slot_filler`; email attendees gated (no bare name reaches a provider).
- **Provider validation** — connected + scope check before any call.
- **Confirmation validation** — writes never execute without the approval path;
  attendee resolution confirms ambiguous matches.
- **Conversation validation** — a reply is interpreted (slot value / correction /
  selection / confirmation / cancellation / new intent) before it's consumed.

---

## 12. Error Handling Standards

- **Categories:** `IntegrationError` (not connected / bad request / invalid
  attendee — 4xx, user-facing), `UpstreamServiceError` (provider down / breaker
  open — retry once then honest message), generic exception (never a raw 500 —
  mapped to JSON by `_register_error_handlers`).
- **Recoverable:** transient upstream → one retry, then a clear "couldn't do that
  right now" message; async queue down → inline fallback.
- **Non-recoverable:** invalid input → ask/clarify; permission denied → tell the
  user to connect/grant.
- **Retry strategy:** one retry on transient upstream (mirrors orchestrator);
  circuit breaker per Graph/provider.
- **Fallback strategy:** every LLM/optional-backend path degrades (deterministic
  router, empty memory, no suggestions) rather than failing the turn.
- **User-friendly messages** are owned in the backend (`action_summary`,
  `smalltalk`, connect prompts) so every client says the same thing.
- **Internal logging:** redacted audit trail (`audit_service` → `AuditLog`);
  `log.warning/exception` for best-effort failures (never swallow silently in a
  way that hides a bug).
- **Monitoring/alerting:** `GET /api/health` reports config + backend health;
  activity/audit logs provide the trail. (No external alerting wired yet.)

---

## 13. Coding Standards

- **Naming:** modules by responsibility (`*_service.py`, `*_connector.py`,
  `*_flow.py`, `*_router.py`); private helpers `_prefixed`; constants UPPER_SNAKE.
- **Folder structure:** feature logic in `automation/`; HTTP in `api/`; providers
  in `integrations/`; data in `models/`; cross-cutting in `services/`.
- **Imports:** absolute (`from app...`); connectors imported lazily where they'd
  create cycles; provider SDK/HTTP isolated to `integrations/`.
- **Dependency injection / services:** business logic in `services/`/`automation/`,
  not in blueprints; connectors resolved through `core/registry`.
- **Providers:** add a `read_`/`preview_`/`execute_` method + a `CAPABILITIES`
  entry; registry + tool catalog + MCP pick it up automatically.
- **Routes/models:** thin blueprints (parse → call service → JSON); mongoengine
  documents key on `ObjectId`; `models/__init__.py` imports all.
- **Error handling / logging:** raise typed errors; `# noqa: BLE001` only on
  documented best-effort paths; never leak secrets.
- **Comments:** explain *why*, not *what*; the codebase favours dense rationale
  comments at non-obvious decision points — match that density.
- **Testing:** deterministic, mocked connectors, full-suite green before merge.
- **Code review:** RCA + regression + docs updated (§5).

---

## 14. AI Assistant Behaviour

The assistant (and any AI developer working here) must:
- **Never hallucinate** provider data — tool results are the source of truth;
  never invent an email/phone/event/response.
- **Ask only for missing *required* info**, and **minimise turns** — infer titles
  from attendees, reuse remembered provider/entity, auto-add a confident single
  match.
- **Use conversation context & memory** — resolve pronouns/omitted entities and
  the remembered event/contact/provider before asking.
- **Distinguish domains** (Contacts vs Email vs Calendar) via the domain router;
  never cross-route.
- **Never search a literal sentence** — extract the entity first
  (`extract_person_query`).
- **Never write without consent** — the approval gate is absolute.
- **Explain failures clearly** and recover when possible; degrade gracefully.
- **Never fabricate provider responses**; if unknown/unavailable, say so.

---

## 15. Epic Documentation (E0–E8)

All epics are **merged into the current line** (`feature/query-pipeline`, folded
from the numbered GitLab-issue branches). Status verified against code
2026-07-22.

### E0 — Chat Assistant Core ✅ (deepest)
- **Purpose:** the conversation engine — intent routing, tool selection, memory,
  confirmation, write-safe execution, multi-step orchestration, chat attachments.
- **Architecture:** `collect_service.collect()`/`_collect_impl()` is the turn hub;
  routing = `domain_router` → `intent_router`/`intent_schemas` → `llm_extractor`
  (+ `reasoning`, `clarifier`, `slot_filler`); domain flows `calendar_flow`,
  `email_flow`, `gmail_query`, contacts flow; **destination-aware travel** via
  `destination_travel.py` (Places confirm → optional calendar location write →
  E3 `plan_travel`); `execution_policy` = the read/write gate; `tool_registry`
  built from connector `CAPABILITIES`; memory via `conversation_context` +
  `services/*`; multi-task via `orchestrator/`
  (`intent_analyzer`→`task_planner`→`dependency_rules`→`engine`).
- **Endpoints:** `/api/automation` (`tools`, `interpret`, `collect`,
  `collect/async`, `chat/stream`, `orchestrate` + `continue`/`confirm`/`provide`,
  `execute`, `approve`, workflows CRUD/run); `/api/chat` (attachments,
  conversations/messages/summary/retrieval-debug); `/api/jobs/<id>` (SSE).
- **Status/work:** implemented far beyond its two tickets (routing extension +
  attachments) — full conversation + orchestration layer. Recent work: domain
  router, contact CRUD, entity extraction, calendar follow-ups + change summaries,
  destination-aware travel chat.
- **Dependencies:** E1 (auth/tokens/connectors). **Consumed by** E3, E4, E5, E8.

### E1 — Auth & Calendar Foundation ✅
- **Purpose:** email/password + Google/Microsoft/Apple OAuth; multi-provider
  calendar read + unified events feed + iOS EventKit sync.
- **Files:** `auth/*`, `integrations/google/auth.py`,
  `integrations/microsoft/auth.py`+`graph_client.py`, calendar connectors,
  `calendar/calendar_aggregator.py`, `integrations/core/*`, models `user`,
  `connected_account`, `ios_synced_event`, `token_lock`, `sync_state`;
  `api/calendar.py`, `api/connections.py`.
- **Endpoints:** `/api/auth/*`, OAuth callbacks (`/api/google`, `/api/microsoft`),
  `/api/connections/*`, `/api/calendar/events`, `/api/calendar/ios-sync`.
- **Status:** implemented; Apple/Microsoft **live** paths gated on external creds.
- **Dependencies:** foundation (none upstream). E1-05 aggregator depends on E1-03
  (Microsoft) landing first.

### E2 — Onboarding & Household Profile ✅
- **Purpose:** household context (profile, partner, children w/ ages+schools,
  locale/postcode) + GDPR erasure (ICO Children's Code).
- **Files:** models `profile`, `family_member`, `erasure_audit`; services
  `profile_service`, `family_member_service`, `locale_validation`,
  `erasure_service`; `api/profile.py`, `api/family_members.py`.
- **Endpoints:** `GET/PUT /api/profile`, `DELETE /api/profile/erasure`,
  `/api/family-members` CRUD.
- **Dependencies:** E1. **Consumed by** E3 (greeting/travel), E4 (gift), E8 (terms).

### E3 — Daily Brief & Personalization ✅
- **Purpose:** morning brief — greeting, weather, travel-to-next-event,
  calendar/email/task summary, term reminders, embedded suggestions; one stable
  envelope, graceful degradation.
- **Files:** `brief/*` (+ `brief/sections/`), `travel/travel_planner.py`,
  connectors `weather`/`maps`/`travel`, `models/brief_cache.py`, services
  `location_service`, `personal_context_service`, `freshness_service`;
  `api/brief.py`, `api/weather.py`, `api/maps.py`, `api/location.py`.
  Chat collects destinations via `automation/destination_travel.py` and writes
  them onto calendar events; the brief only **consumes** event `location`
  (no destination inference in E3).
- **Endpoints:** `GET /api/brief` (+ `/daily`); supporting weather/maps/location.
- **Dependencies:** E1, E2, E4 (suggestions), E8 (termReminders), E0 (chat
  location attach for travel).

### E4 — Generic Suggestion Engine ✅
- **Purpose:** proactive suggestions via a rule-plugin framework + AI ranking/copy.
- **Files:** `automation/suggestion_engine.py`, `suggestion_ai.py`,
  `automation/suggestion_rules/*` (live: calendar/travel/weather/gift/tasks/meet/
  gmail/public-holiday/term-date; **stubs**: chat/groups/news/keep/travel),
  `models/suggestion.py`, `services/suggestion_service.py`, `api/suggestions.py`.
- **Endpoints:** `POST /api/suggestions/generate`, `GET /api/suggestions`,
  lifecycle `.../<id>/view|accept|complete|dismiss|snooze|expire|archive`.
- **Dependencies:** E1/E2/E3/E8. **Outcome linkage** → E5.

### E5 — Trust & Activity Log ✅
- **Purpose:** product-facing feed of approved writes + suggestion outcomes,
  distinct from the internal `AuditLog`.
- **Files:** models `activity_log` (product) vs `audit_log` (internal),
  `services/activity_log_service.py`, `api/activity.py` (+ internal `api/audit.py`).
- **Endpoints:** `GET /api/activity`; internal `GET /api/audit/logs`.
- **How every automation appears:** written on `/approve` execution and on
  suggestion accept/complete. **Dependencies:** E0, E4.

### E6 — Voice STT & TTS ⚠️ (endpoints live, stub default)
- **Purpose:** server-side STT/TTS (native primarily uses TTS read-back).
- **Files:** `integrations/voice/service.py` (`build_provider`), `voice/base.py`,
  `voice/stub_provider.py` (default, credential-free),
  `integrations/google/speech_connector.py` (real Google, gated), `api/voice.py`.
- **Endpoints:** `POST /api/voice/transcribe`, `POST /api/voice/synthesize`.
- **Status:** pipeline live; real Google cloud path fully coded but selected only
  when `VOICE_PROVIDER=google` + `google-cloud-speech`/`-texttospeech` + creds
  (503 when unconfigured). **Dependencies:** E1; consumed by E0 voice mode.

### E7 — Notifications & Paywall ⚠️ (built but gated)
- **Purpose:** hybrid push (FCM/APNs) + device registry (quiet hours, 2/day cap);
  Stripe day-7 paywall (soft-nudge / hard-block, OFF for UAT).
- **Files:** `push/push_service.py`, `push/push_client.py` (Disabled default +
  `FcmApnsPushClient` **TODO(credentials) stub**), models `device_token`,
  `push_notification_log`; `billing/billing_service.py`,
  `billing/stripe_client.py` (Disabled default + fully-coded `RealStripeClient`,
  inactive until keys), models `subscription`, `webhook_event`; `api/push.py`,
  `api/billing.py`.
- **Endpoints:** `/api/push/register|unregister`; `/api/billing/status|checkout|
  webhook`.
- **Status:** registry/service/API implemented; **real push delivery is a
  no-op stub** (no FCM/APNs creds); Stripe coded but inactive; paywall toggles
  OFF. **Blocked externally** on hosting + FCM/APNs and Stripe test keys.

### E8 — School Term Dates via Chat ✅
- **Purpose:** upload school-term PDF/photo in chat → Gemini extracts →
  **mandatory confirm/edit** → save to family member → surface in brief
  `termReminders` + a `term_date` suggestion.
- **Files:** `automation/term_date_extractor.py` (Gemini `gemini-2.5-pro` vision),
  `services/term_date_service.py`, `api/term_dates.py`, `brief/term_reminders.py`,
  `suggestion_rules/term_date.py`, storage on `family_member.py`.
- **Endpoints:** `POST /api/term-dates/extract` (from `attachment_id`),
  `POST /api/term-dates/confirm`; upload via `POST /api/chat/attachments`.
- **Dependencies:** E0 (attachments), E2 (family storage), E3/E4 (surfacing).

---

## 16. Epic Dependency Graph

```
E1 Auth & Calendar ──┬──▶ E0 Chat Assistant Core ──▶ E5 Activity Log (approved writes)
   (foundation)      │            │
                     │            └──▶ E8 Term Dates (chat upload)
                     │
E2 Onboarding/Profile┤──▶ E3 Daily Brief ───────────▶ E7 Push (brief/travel/gift reminders)
                     │        ▲   ▲
                     │        │   │
                     └──▶ E4 Suggestion Engine ──▶ E5 (suggestion outcomes)
                              │                    E7 Paywall (independent, Stripe-gated)
                              └──▶ feeds E3 "suggestions"
E8 ──(termReminders)──▶ E3 ;  E4 term_date rule ──▶ consumes E8 saved dates
```
- **Data flow:** E1 supplies identity + connectors + tokens; E2 supplies household
  context; E0 executes actions and feeds E5; E3 composes E1/E2/E4/E8 outputs; E7
  delivers E3/E4 content.
- **Shared services:** connector framework (`integrations/`), Gemini
  (`llm_extractor`/`reasoning`), memory (`services/` + Qdrant), token infra
  (`core/token_*`), activity/audit logging.
- **Shared models:** `user`, `connected_account`, `person`, `knowledge_item`,
  `activity_log`, `family_member`, `profile`.
- **Merge strategy:** every epic already folded into the current line; new work
  branches off it and merges back after full-suite green (§17).

---

## 17. Branch Strategy

- **Current working branch:** `1-epic-e0-chat-assistant-core` (the shared line;
  local dev has also used `feature/query-pipeline`). All epic branches
  (`1-epic-e0-…`, `2-epic-e1-…`, `19-us-e2-…`, `4/5/6-epic-…`, `31-…`,
  `feature/32-…`, `feature/33-…`, `feature/E8-…`) are **merged/ancestors** of it.
- **Merge order = dependency order:** E1 → E2 → E0 → E3 → E4 → E5 → E8 → E6/E7
  (E6/E7 are leaf/gated and can land last).
- **After every merge:** run smoke tests (`/api/health`, affected endpoints via
  Swagger), run the **full backend suite**, update the affected docs (§18).
- **Conflict handling (mandatory):** if a merge conflict occurs, **STOP
  immediately** — analyse it, explain the root cause, present the conflicting
  hunks, propose the safest resolution, and **wait for approval**. **Never
  auto-resolve a complex conflict silently.**

---

## 18. Documentation Update Policy

Whenever a feature changes, update — in the same change:
- `README.md` (setup/behaviour), `API_DOCUMENTATION.md` (endpoint/response
  contract, new `reply` kinds/result shapes), `ARCHITECTURE.md` (flows/diagrams),
  `docs/flowcharts/` (if a flow changed), `docs/epics/` + `docs/solutions/`
  (epic/ticket status), developer notes, migration notes, testing notes, and
  **this `PROJECT_DOCUMENTATION.md`**. Never leave documentation behind the code.

---

## 19. Future Roadmap

- **Completed:** E0–E5, E8 (functional); the routing/contacts/calendar
  conversation-engine work (domain router, contact CRUD, entity extraction,
  event follow-ups + change summaries, read-only routing).
- **In progress:** *Phase 2 of the ChatGPT-behaviour work* — remembered-entity
  memory (contact/event follow-ups like "update the email" after selecting a
  contact), email "did you send it?" status, provider persistence on mail
  follow-ups, cross-turn pronoun/omitted-entity resolution.
- **Planned:** contact delete confirm-turn + multi-match numbered pick;
  Outlook-write live e2e coverage; company/address contact fields; documenting
  new `contacts_search`/`contacts_write` reply kinds in `API_DOCUMENTATION.md`.
- **Blocked (external):** E7 real push (FCM/APNs creds + hosting) and Stripe
  activation (test keys); E1 Apple/Microsoft live paths (provider creds); E6 real
  Google voice (creds + packages).
- **Technical debt / known issues:** retried write could double-create (needs
  idempotency key); Gmail is intentionally send-disabled (documented, not a bug);
  Outlook contact search is prefix-only server-side (client re-filter compensates);
  `docs/tickets.md` status column is stale.
- **Scalability:** connector circuit breakers + token-refresh lock in place;
  brief sections run in parallel with timeouts; async LLM offload via Celery.
- **Security:** Fernet-encrypted refresh tokens, user-scoped data, redacted audit
  log, HIBP password check, OAuth PKCE; future: external alerting/monitoring.
- **AI improvements:** deeper entity memory, better multi-step orchestration,
  richer suggestion ranking.

---

## 20. Repository Audit Method

This document was produced by **auditing the actual code** (not older docs):
scanning `backend/app/` structure, reading the app factory/config, the connector
framework, models, services, routes, and the automation engine, and
cross-checking each epic's status against live models/routes/blueprints. Where
`docs/tickets.md` (stale) disagreed with the code, the code was taken as truth and
reconciled with `docs/epics/index.md` + `docs/solutions/README.md`. Full backend
suite at audit time: **1807 passed, 1 skipped**. Keep this file in sync with the
code on every change (§18).
