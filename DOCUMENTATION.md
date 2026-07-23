# Google Automation Hub — Developer & Architecture Guide

The canonical guide to **how this backend is built and how to work on it**. It
complements the other docs rather than repeating them:

| Doc | Audience | Contents |
|---|---|---|
| **DOCUMENTATION.md** (this file) | Backend developers / maintainers | Architecture, internals, data flow, how to extend |
| [README.md](README.md) | Anyone setting it up | Feature list, step-by-step local setup, common errors |
| [API_DOCUMENTATION.md](API_DOCUMENTATION.md) | Frontend developers | Full REST reference — every endpoint, request/response, wiring guide |
| [FRONTEND_INTEGRATION.md](FRONTEND_INTEGRATION.md) | Frontend developers | One-variable integration for an externally-hosted frontend (CORS/cookies) |
| [GOOGLE_AUTOMATION_HUB.md](GOOGLE_AUTOMATION_HUB.md) | Reviewers | Build/audit report — what was added, security controls, Google Cloud setup |

> `FRONTEND_INTEGRATION.md` currently lives on the `feature/external-frontend` branch.

---

## 1. What this is

A backend that lets a user connect their Google account and then run Google
actions — calendar, Gmail, Contacts, Tasks, Meet, plus Maps/Weather — either
through a **natural-language chat flow** or as **saved workflows**. Two design
rules define the whole system:

1. **Read now, write only after approval.** Every tool is tagged `read` or
   `write`. Write tools always go **preview → explicit approval**; they never
   fire on the first call.
2. **The tool catalog is the single source of truth.** The REST API, the
   natural-language engine, and the optional MCP server all execute the *same*
   catalog through the *same* policy, so behaviour can't drift between them.

---

## 2. System overview

```
                     ┌──────────────────────────────────────────────┐
   Browser / SPA     │                 Flask backend                 │
  (Vite reference    │                                               │
   app, or an        │   app/__init__.py  (app factory)              │
   external          │     ├─ flask-cors  (/api/*, credentials)      │
   frontend) ─HTTPS─▶│     ├─ flask-limiter                          │
                     │     └─ blueprints:                            │
                     │          auth · google_oauth · connections    │
                     │          maps · automation · audit            │
                     │                    │                          │
                     │        ┌───────────┴───────────┐              │
                     │        ▼                       ▼              │
                     │   Automation engine       Integrations        │
                     │   (intent → collect →      (connectors)        │
                     │    execute/approve)            │              │
                     │        │                       ▼              │
                     │        │                 GoogleConnector ──────┼──▶ Google APIs
                     │        │                 (read/preview/exec)   │    (Calendar, Gmail,
                     │        ▼                       │              │     People, Tasks, …)
                     │   Gemini (optional            token_manager    │
                     │    NL→params assist)          (encrypted        │
                     │                                refresh tokens)  │
                     └───────────────┬──────────────────┬────────────┘
                                     ▼                  ▼
                                  MongoDB         Google OAuth 2.0
                          (users, accounts,       (PKCE, incremental
                           workflows, runs,        authorization)
                           audit log)

  Alternate interface: app/mcp/ exposes the SAME tool catalog over the Model
  Context Protocol (enabled by GOOGLE_MCP_ENABLED).
```

**Request path:** browser → `/api/*` → blueprint route → `@login_required`
resolves the user → automation engine and/or a connector → Google API →
JSON response. Every executed action is written to the audit log (content-free).

---

## 3. Tech stack

- **Python 3.12**, **Flask 3** (app-factory pattern), **gunicorn** in prod
- **MongoDB** via **MongoEngine** (schema-less; collections/indexes created lazily)
- **flask-cors** (credentialed, env-driven origins) · **flask-limiter** (rate limits)
- **PyJWT** (app session) · **cryptography/Fernet** (token encryption at rest)
- **google-auth / google-api-python-client** (OAuth + Google APIs)
- **Google Gemini** (optional natural-language → tool-parameter assist)
- **mcp** (optional Model Context Protocol server)
- Tests: **pytest** + **mongomock** (no live DB/network)
- Reference frontend: **Vite + React 18** ([frontend/](frontend/))

---

## 4. Repository layout

```
mcp/
├── backend/                     # ← the application
│   ├── wsgi.py                  # entry point: create_app(); `gen-key` CLI command
│   ├── app/
│   │   ├── __init__.py          # app factory: extensions, blueprints, health, errors
│   │   ├── config.py            # all config from env (Config / TestConfig)
│   │   ├── extensions.py        # MongoEngine, CORS, Limiter singletons
│   │   ├── api/                 # HTTP layer (blueprints)
│   │   │   ├── connections.py   #   connect/disconnect Google services
│   │   │   ├── automation.py    #   tools, interpret, collect, execute, approve, workflows
│   │   │   ├── maps.py          #   maps reads + Static Maps image proxy
│   │   │   └── audit.py         #   read-only audit log
│   │   ├── auth/                # sign-in + session
│   │   │   ├── routes.py        #   /api/auth/*, /api/google/oauth/callback
│   │   │   └── session.py       #   issue/verify app JWT cookie; @login_required
│   │   ├── automation/          # the natural-language engine (see §7)
│   │   │   ├── tool_registry.py #   catalog built from connector capabilities (source of truth)
│   │   │   ├── execution_policy.py #  read-now vs preview→approve (single rule)
│   │   │   ├── intent_router.py #   deterministic keyword → tool routing
│   │   │   ├── llm_extractor.py #   optional Gemini: pick tool + fill params
│   │   │   ├── collect_service.py# "type once, fill gaps, approve" orchestration
│   │   │   ├── intent_schemas.py #  per-intent required fields + payload compiler
│   │   │   ├── slot_filler.py   #   deterministic field extraction (dates, times, emails…)
│   │   │   ├── clarifier.py     #   describes what still needs confirming
│   │   │   ├── smalltalk.py     #   greetings / capabilities / off-topic replies
│   │   │   └── workflow_service.py# saved-workflow CRUD + runs
│   │   ├── integrations/
│   │   │   ├── core/            # provider-agnostic connector plumbing
│   │   │   │   ├── base_connector.py    # 8-method contract + GoogleConnector base
│   │   │   │   ├── token_manager.py     # encrypted refresh tokens, access-token cache
│   │   │   │   ├── crypto.py            # Fernet encrypt/decrypt + key gen
│   │   │   │   ├── permission_policy.py # IntegrationError hierarchy + connection checks
│   │   │   │   ├── scope_registry.py    # service → OAuth scopes
│   │   │   │   └── audit_service.py     # writes content-free audit entries
│   │   │   └── google/         # one connector per service + OAuth helper
│   │   │       ├── auth.py      #   OAuth Authorization-Code + PKCE + encrypted state
│   │   │       ├── registry.py  #   service key → connector class
│   │   │       └── *_connector.py
│   │   ├── mcp/                 # optional MCP server exposing the same catalog
│   │   └── models/             # MongoEngine documents (see §8)
│   ├── requirements.txt · Dockerfile · entrypoint.sh · conftest.py · tests/
├── frontend/                    # Vite/React reference client (voice.ts = STT/TTS)
├── docker-compose.yml           # local full stack (backend + frontend + mongo)
├── docker-compose.prod.yml      # prod stack (Caddy + nginx + backend + mongo)
├── Caddyfile                    # auto-TLS reverse proxy for prod
└── src/                         # LEGACY TypeScript MCP server — unrelated to backend/
```

---

## 5. Request lifecycle & app factory

`create_app()` in [app/__init__.py](backend/app/__init__.py):

1. Loads [config.py](backend/app/config.py) (all values from env; import-safe even
   when secrets are missing, so misconfiguration is reported via `/api/health`
   instead of crashing).
2. Initializes extensions: MongoEngine, **CORS** on `r"/api/*"` with
   `supports_credentials=True` and origins from `GOOGLE_ALLOWED_ORIGINS`, and the
   rate limiter.
3. Registers the six blueprints (all prefixed `/api/...`), a public
   `GET /api/health`, and JSON error handlers.

**Error handling:** connector/domain errors raise `IntegrationError` subclasses
(`NotConnectedError`, `ConfirmationRequiredError`, `UpstreamServiceError`,
`MapsNotConfiguredError`, …), each carrying an HTTP status and a stable
`{"error", "message"}` JSON shape. Unhandled exceptions become a generic 500.

**Rate limiting:** OAuth endpoints and automation endpoints are limited
(`OAUTH_RATE_LIMIT`, `AUTOMATION_RATE_LIMIT`). Storage defaults to `memory://`
(per-process; use a shared `RATELIMIT_STORAGE_URI` if you run multiple workers).

---

## 6. Authentication & session

Two distinct token systems — don't confuse them:

**A) Google OAuth (server-side only)** — [integrations/google/auth.py](backend/app/integrations/google/auth.py)
- Authorization-Code flow with **PKCE (S256)** on every request.
- `state` is a **Fernet-encrypted** JSON blob holding the PKCE verifier + flow
  metadata → strong CSRF protection; clients can't read or forge it. Short TTL
  (`OAUTH_STATE_TTL_SECONDS`).
- **Incremental authorization**: sign-in requests only identity scopes; each
  "Connect <service>" adds just that service's scopes to one accumulating grant.
- Refresh tokens are stored **encrypted** ([token_manager.py](backend/app/integrations/core/token_manager.py));
  access tokens are minted on demand and cached in-process only.

**B) App session (browser-facing)** — [auth/session.py](backend/app/auth/session.py)
- After sign-in the backend issues a short **JWT** and sets it as an **httpOnly,
  SameSite cookie** (`gah_session`) — never readable by JS, never a Google token.
- `Authorization: Bearer <jwt>` is also accepted (non-browser clients, tests).
- `@login_required` resolves the cookie/bearer → `g.current_user`, else 401.

**Sign-in flow:**
```
Frontend GET /api/auth/login/google → {authorization_url}
  → browser to Google consent
  → Google redirects to /api/google/oauth/callback (backend)
  → backend verifies id_token, upserts User, sets gah_session cookie
  → 302 to FRONTEND_URL/dashboard?signed_in=1
```
Cross-origin cookie behaviour (SameSite/Secure) for an externally-hosted
frontend is covered in [FRONTEND_INTEGRATION.md](FRONTEND_INTEGRATION.md).

---

## 7. The automation engine

This is the heart of the product: turn a sentence into a safe, confirmed action.

### 7.1 The catalog & the policy
- [tool_registry.py](backend/app/automation/tool_registry.py) builds the catalog
  by scanning every connector's `CAPABILITIES`. Tool name = `<connector>_<action>`
  (e.g. `gmail_send_message`). Each tool carries `mode` (`read`/`write`) and a
  JSON input schema.
- [execution_policy.py](backend/app/automation/execution_policy.py) `run()` is the
  **one** place that enforces the safety rule and is used by the REST API, the
  workflow runner, and the MCP server:
  - `read` → execute immediately → `{mode:"read", result}`
  - `write`, not confirmed → `{mode:"write", requires_confirmation:true, preview}`
  - `write`, `confirmed=true` → execute → `{mode:"write", executed:true, result}`

### 7.2 Intent routing (rules + optional LLM)
- [intent_router.py](backend/app/automation/intent_router.py) is deterministic:
  keyword rules → candidate tools + best-effort params. Works with **no** LLM.
- [llm_extractor.py](backend/app/automation/llm_extractor.py) layers **Gemini** on
  top when `LLM_ASSIST_ENABLED` + `GEMINI_API_KEY` are set: it picks the tool and
  fills parameters from the catalog schemas, falling back silently to the rules
  on any error. Tests run with the LLM disabled for determinism.

### 7.3 The chat / "collect" flow
[collect_service.py](backend/app/automation/collect_service.py) drives *"type
once, fill the gaps, then approve"* via `POST /api/automation/collect`. Per turn:

```
message + prior state
   │
   ├─ mid-collection? keep the same intent (a short answer ≠ a new request)
   │    else re-detect intent (rules + LLM)
   │
   ├─ no tool matched → smalltalk.reply()  (greeting / capabilities / off-topic)
   ├─ tool needs an unconfigured service (e.g. Maps w/o key) → friendly bail-out
   │
   ├─ extract fields: slot_filler (deterministic) + llm_extractor (coerced)
   ├─ merge into `collected`
   │
   ├─ incomplete → return questions for the missing required fields
   │               (+ Gemini-phrased `ask`) and the state to send back
   └─ complete   → schema.compile() → payload → hand to /execute or /approve
```

Supporting pieces: [intent_schemas.py](backend/app/automation/intent_schemas.py)
(required fields per intent + payload compiler), [slot_filler.py](backend/app/automation/slot_filler.py)
(dates/times/durations/emails, calendar vs generic extractors), and
[clarifier.py](backend/app/automation/clarifier.py) (human description of what a
suggestion will do / still needs).

### 7.4 Destination-aware travel
[destination_travel.py](backend/app/automation/destination_travel.py) handles
"I'm going to X" / "take me to X": Places search → confirm or numbered
disambiguation → optional attach to a location-less upcoming calendar event →
[`travel_planner.plan_travel`](backend/app/travel/travel_planner.py) (Epic E3).

After every successful calendar **create/update** (including conflict-resolved
time changes), the same module's `enrich_after_calendar_write` auto-resolves
place-like titles/locations, persists `location` on the event, plans travel,
and warms the brief travel cache so **`GET /api/brief`** returns a populated
`travel` object.

- Reply kinds: `place_confirm`, `place_selection`, `event_location_confirm`,
  `travel_plan`, `place_not_found`.
- State: `calendar_context.pending_destination` (round-trip with `state`).
- Details and which E3 APIs to hit: [API_DOCUMENTATION.md](API_DOCUMENTATION.md) §7
  *Destination-aware travel* / *Which Epic E3 APIs to test*;
  tests in `tests/test_destination_travel.py`.

### 7.5 Workflows
[workflow_service.py](backend/app/automation/workflow_service.py) is CRUD for
saved workflows plus run tracking. `POST /workflows/<id>/run` executes the stored
action through the same `execution_policy.run()`; a write without
`auto_confirm` pauses the run `AWAITING_APPROVAL` and returns a preview.

---

## 8. The integrations layer (connectors)

Every service is a connector implementing the 8-method contract in
[base_connector.py](backend/app/integrations/core/base_connector.py). `GoogleConnector`
implements the generic behaviour so a service connector only declares
capabilities and handlers.

**Handler naming convention** (dispatched by mode):
```
read_<action>(params)     -> dict   # no side effects
preview_<action>(params)  -> dict   # no side effects; shown for confirmation
execute_<action>(params)  -> dict   # performs the write; only after approval
```

`GoogleConnector` centralizes: connection status, permission checks
(`validate_permissions`), the authenticated Google API client (via
`token_manager.get_access_token`), upstream error mapping, and **audit logging**.
The audit summary is deliberately **content-free** — it stores counts, ids and
scalars, never email bodies/snippets/raw payloads (`_AUDIT_SKIP_KEYS`).

Supporting core modules:
- [token_manager.py](backend/app/integrations/core/token_manager.py) — encrypted
  refresh tokens, on-demand access tokens (in-process cache), refresh on expiry,
  `invalid_grant` → mark revoked, per-service scope "forget", full revoke.
- [scope_registry.py](backend/app/integrations/core/scope_registry.py) — service →
  OAuth scopes + `SIGNIN_SCOPES`.
- [permission_policy.py](backend/app/integrations/core/permission_policy.py) — the
  `IntegrationError` hierarchy + connection/availability checks.
- [crypto.py](backend/app/integrations/core/crypto.py) — Fernet encrypt/decrypt;
  `generate_key()` (exposed as `flask gen-key`).

Services registered in [google/registry.py](backend/app/integrations/google/registry.py):
`gmail`, `contacts`, `calendar`, `tasks`, `meet`, `maps`, `weather`. (Maps &
Weather are API-key based and need no OAuth.)

---

## 9. Data model (MongoDB)

| Collection | Model | Key fields | Purpose |
|---|---|---|---|
| `users` | `User` | `google_subject_id` (unique), `email` (unique), `display_name`, `avatar_url`, `last_login_at` | Identity; no passwords |
| `connected_accounts` | `ConnectedAccount` | `user_id`, `provider`, `provider_account_id`, `encrypted_refresh_token`, `granted_scopes[]`, `connection_status`, `token_expiry` | The user's Google grant (tokens encrypted) |
| `automation_workflows` | `AutomationWorkflow` | `user_id`, `name`, `trigger_type`, `trigger_config`, `action_config`, `enabled` | Saved automations |
| `automation_runs` | `AutomationRun` | `workflow_id`, `status` (pending/running/awaiting_approval/succeeded/failed/rejected), summaries | Execution history |
| `audit_logs` | `AuditLog` | `user_id`, `action_name`, `connector`, request/result **metadata**, confirmation flags, `created_at` | Content-free action trail |

All models are registered in [models/__init__.py](backend/app/models/__init__.py);
indexes are created lazily by MongoEngine on first use.

---

## 10. API surface

All endpoints are under `/api`. **Auth** = session cookie or bearer JWT. Full
request/response detail is in [API_DOCUMENTATION.md](API_DOCUMENTATION.md).

| Method | Path | Auth | Purpose |
|---|---|---|---|
| GET | `/api/health` | public | Status + missing-config report |
| GET | `/api/auth/login/google` | public | Start sign-in → `{authorization_url}` |
| GET | `/api/google/oauth/callback` | public | OAuth redirect target → 302 to frontend |
| GET | `/api/auth/me` | ✓ | Current user |
| POST | `/api/auth/logout` | public | Clear session cookie |
| GET | `/api/connections` | ✓ | Per-service connection status |
| GET | `/api/connections/{svc}/capabilities` | ✓ | A service's actions |
| POST | `/api/connections/{svc}/connect` · `/disconnect` | ✓ | Manage a service grant |
| POST | `/api/connections/account/revoke` | ✓ | Revoke the whole Google grant |
| GET | `/api/automation/tools` | ✓ | The tool catalog |
| POST | `/api/automation/interpret` | ✓ | NL → tool suggestions |
| POST | `/api/automation/collect` | ✓ | Slot-filling chat turn |
| POST | `/api/automation/execute` · `/approve` | ✓ | Run read / approve write |
| GET·POST·GET·PATCH·DELETE | `/api/automation/workflows[...]` | ✓ | Workflow CRUD |
| GET·POST | `/api/automation/workflows/{id}/runs` · `/run` | ✓ | Run history / run now |
| POST | `/api/maps/search` · `/directions` · `/distance-matrix` | ✓ | Maps reads |
| GET | `/api/maps/static-map` | ✓ | Static Maps image proxy (key stays server-side) |
| GET | `/api/audit/logs` | ✓ | The caller's audit entries |

---

## 11. Configuration reference

From [config.py](backend/app/config.py) (see [backend/.env.example](backend/.env.example)).

| Variable | Default | Notes |
|---|---|---|
| `SECRET_KEY` | dev value | Flask secret; set in prod |
| `MONGODB_URI` | `mongodb://localhost:27017/automation_hub` | DB connection |
| `GOOGLE_OAUTH_CLIENT_ID` / `_SECRET` | — | **Required** for sign-in |
| `GOOGLE_OAUTH_REDIRECT_URI` | `http://localhost:5000/api/google/oauth/callback` | Must match Google Console + public host |
| `GOOGLE_TOKEN_ENCRYPTION_KEY` | — | **Required** Fernet key (`flask gen-key`) |
| `FRONTEND_URL` | `http://localhost:5173` | Post-login redirect + default CORS origin |
| `GOOGLE_ALLOWED_ORIGINS` | = `FRONTEND_URL` | **CSV** of allowed browser origins (no `*` with credentials) |
| `GOOGLE_MAPS_API_KEY` | — | Enables Maps/Static Maps |
| `GEMINI_API_KEY` / `GEMINI_MODEL` | — / `gemini-2.5-pro` | Optional NL assist |
| `LLM_ASSIST_ENABLED` | `true` | Master switch for the LLM layer |
| `DEFAULT_TIMEZONE` | `UTC` | Date/time resolution in the collect flow |
| `GOOGLE_AUTOMATION_ENABLED` | `true` | Gate the automation blueprint |
| `GOOGLE_MCP_ENABLED` | `false` | Enable the MCP server interface |
| `APP_JWT_SECRET` / `APP_JWT_TTL_SECONDS` | = `SECRET_KEY` / 7d | Session JWT |
| `SESSION_COOKIE_SECURE` / `_SAMESITE` / `_NAME` | `false` / `Lax` / `gah_session` | Session cookie (see FRONTEND_INTEGRATION for cross-site) |
| `RATELIMIT_STORAGE_URI` | `memory://` | Use shared storage for multi-worker |
| `OAUTH_RATE_LIMIT` / `AUTOMATION_RATE_LIMIT` | `20/min` / `60/min` | Per-endpoint limits |

`GET /api/health` reports which **required** values are missing, so you can boot
first and configure second.

---

## 12. Running & testing

**Local (native):**
```bash
# backend
cd backend && pip install -r requirements.txt
cp .env.example .env            # fill GOOGLE_OAUTH_* + generate GOOGLE_TOKEN_ENCRYPTION_KEY
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
flask --app wsgi run            # http://localhost:5000  (needs MongoDB running)

# frontend (reference client)
cd frontend && npm install && npm run dev   # proxies /api to :5000
```

**Local (Docker):** `docker compose up --build` → backend `:5000`, frontend
`:8080`, Mongo `:27017`.

**Tests:** `pytest` (from `backend/`) — 67 tests, in-memory `mongomock`, LLM
disabled. See `conftest.py` / `TestConfig`. Frontend build check: `npm run build`
(runs `tsc --noEmit && vite build`).

Full step-by-step (Google Cloud setup, enabling APIs, common errors) is in
[README.md](README.md).

---

## 13. Deployment

Production stack ([docker-compose.prod.yml](docker-compose.prod.yml)):
`Caddy (auto-TLS) → nginx (serves the SPA + proxies /api) → gunicorn → MongoDB`,
all **same-origin** on `https://${DOMAIN}`.

Before first boot: DNS for `${DOMAIN}`, ports 80/443 open, fill root `.env`
(`DOMAIN`, `MONGO_USER`, `MONGO_PASSWORD`) and `backend/.env` (secrets), and
register `https://${DOMAIN}/api/google/oauth/callback` in the Google OAuth client.
`docker compose -f docker-compose.prod.yml up -d --build`.

For an **externally-hosted** frontend (different origin), the prod compose reads
`FRONTEND_URL`, `GOOGLE_ALLOWED_ORIGINS`, `GOOGLE_OAUTH_REDIRECT_URI`,
`SESSION_COOKIE_SAMESITE/SECURE` from the root `.env` (defaults preserve the
same-origin setup). Recipes are in [FRONTEND_INTEGRATION.md](FRONTEND_INTEGRATION.md).

---

## 14. Security model (summary)

- No passwords — identity is the Google account (verified `id_token`).
- OAuth: PKCE + encrypted/expiring `state` (CSRF), incremental scopes, single
  server-configured redirect URI.
- Refresh tokens **encrypted at rest** (Fernet); access tokens in-process only,
  never returned to the browser. Maps/Gemini keys stay server-side.
- Session is an httpOnly cookie JWT; `SESSION_COOKIE_SECURE=true` in prod.
- **Writes require explicit approval** (`execution_policy` + connector
  `execute_approved_action` enforce `confirmed=True`).
- Per-user isolation: connections, workflows, runs, and audit logs are all keyed
  by `user_id`. Audit entries are content-free.
- Rate limiting on OAuth + automation endpoints.

---

## 15. Extending: add a new tool / connector

1. **Write the connector** in `app/integrations/google/<svc>_connector.py`,
   subclassing `GoogleConnector`:
   ```python
   class NotesConnector(GoogleConnector):
       key = "notes"; label = "Notes"; service_key = "notes"
       google_api = "keep"; google_api_version = "v1"
       CAPABILITIES = [
           {"name": "list_notes", "mode": "read",  "description": "...", "params": {...}},
           {"name": "create_note", "mode": "write", "description": "...", "params": {...}},
       ]
       def read_list_notes(self, params): ...
       def preview_create_note(self, params): ...   # no side effects
       def execute_create_note(self, params): ...    # the actual write
   ```
2. **Register it** in [google/registry.py](backend/app/integrations/google/registry.py)
   (`CONNECTOR_CLASSES["notes"] = NotesConnector`).
3. **Declare its scopes** in [scope_registry.py](backend/app/integrations/core/scope_registry.py).
4. The tool catalog, `execute/approve`, and MCP all pick it up automatically —
   `tool_registry` derives `notes_list_notes` / `notes_create_note`, and
   `execution_policy` routes read vs write correctly with **no extra code**.
5. *(Optional, for the chat flow)* add keyword rules in
   [intent_router.py](backend/app/automation/intent_router.py) and an
   [intent_schemas.py](backend/app/automation/intent_schemas.py) entry so users
   can reach it in natural language.
6. **Test:** add a case under `backend/tests/` (mock the Google client), run `pytest`.

---

## 16. Voice input (frontend)

The reference SPA supports hands-free dictation via the Web Speech API in
[frontend/src/voice.ts](frontend/src/voice.ts) (`useDictation`) plus `speechSynthesis`
for TTS. It stays listening across short pauses (`continuous` + a silence timer)
and rebuilds the transcript per `onresult` event, merging only adjacent
prefix-extensions so cumulative Android snapshots don't duplicate words. The
same pattern is what an external frontend should use for voice. *(The STT fix
lives on the `feature/stt` branch.)*
