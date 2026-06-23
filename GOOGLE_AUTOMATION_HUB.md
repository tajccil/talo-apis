# Google Automation Hub

A reusable, provider-neutral **Google-connected automation platform**. Users sign in
with Google, connect each Google service individually, and run automations where
**every write action requires explicit in-UI approval**. Built to add future
providers (Outlook, Slack, WhatsApp, Stripe, CRM) without touching Google core logic.

This was added as **isolated modules** (`backend/`, `frontend/`) alongside the
pre-existing TypeScript Calendar MCP server, which is left fully intact.

---

## 1. Initial audit findings

**Framework / stack actually found (the prompt's "expected" stack was NOT present):**
- The repo root was a **Node.js + TypeScript** project: a single-user **Google
  Calendar MCP server** (`@modelcontextprotocol/sdk`, `googleapis`, `zod`, `tsx`).
- **No** React/Vite frontend, **no** Flask, **no** PostgreSQL, **no** JWT, **no**
  Docker, **no** Socket.IO. None of those existed.
- **Existing authentication:** a one-time CLI OAuth helper (`scripts/google-oauth.ts`)
  that stored a **single user's** Calendar token in `data/google-token.json`. Single
  developer's OAuth client; Calendar scope only; no multi-user concept.
- **Existing Google integration:** Calendar only (`src/google/*`, `src/automation/*`),
  domain-flavored (birthday / restaurant / hotel booking via webhook).
- **Existing DB models:** none (no database at all).
- **Existing tests:** one Node test for the automation rule engine (`test/rules.test.ts`).

**Missing pieces (everything this delivery adds):** multi-user Google sign-in,
per-user encrypted token storage, incremental per-service authorization, Gmail /
Contacts / Tasks / Meet / Maps connectors, a confirmation-gated automation engine,
audit logging, a web UI, a provider-neutral connector architecture, and an optional
MCP layer over a shared tool registry.

**Decision:** rather than mutate the TS project (risking its behavior), the platform
was built as a **separate Python/Flask backend + React/Vite frontend** in new
directories. This satisfies "keep existing app working" cleanly and matches the
prompt's intended stack. A test (`tests/test_existing_project.py`) guards that the TS
project is untouched.

**Risks considered:** (a) breaking the existing TS server — mitigated by full
isolation + guard test; (b) leaking secrets to the browser — mitigated by backend-only
token handling + Maps proxy; (c) accidental writes — mitigated by mandatory preview →
approve on every write tool.

---

## 2. Files added and changed

**Changed:** none of the existing project files were modified. Only `.gitignore` was
extended (Python/venv/frontend ignores; existing rules preserved).

**Added — backend (`backend/`):**
```
app/__init__.py                      app factory, blueprint + error-handler wiring, /api/health
app/config.py                        env-driven config (+ TestConfig)
app/extensions.py                    db, migrate, cors, limiter singletons
app/models/                          user, connected_account, automation_workflow,
                                     automation_run, audit_log, GUID/JSON portable types
app/integrations/core/               crypto, scope_registry, token_manager,
                                     base_connector, permission_policy, audit_service
app/integrations/google/             auth (OAuth+PKCE), gmail/contacts/calendar/tasks/
                                     meet/maps connectors, registry, schemas
app/automation/                      tool_registry, intent_router, execution_policy,
                                     preview_service, workflow_service
app/auth/                            session (JWT cookie), routes (sign-in + OAuth callback)
app/api/                             connections, automation, audit, maps blueprints
app/mcp/                             server.py + tools/ + README (feature-flagged)
migrations/                          alembic.ini, env.py, versions/0001_initial.py
wsgi.py, conftest.py, pytest.ini, requirements.txt
tests/                               8 test modules (38 tests)
Dockerfile, entrypoint.sh, .dockerignore, .env.example
```

**Added — frontend (`frontend/`):**
```
index.html, package.json, vite.config.ts, tsconfig.json
src/main.tsx, src/App.tsx, src/styles.css
src/api/client.ts                    fetch wrapper (cookies, no token storage)
src/auth/useAuth.tsx                 session context
src/pages/Landing.tsx                landing + "Continue with Google"
src/pages/Dashboard.tsx              connection cards
src/pages/AutomationChat.tsx         prompt → preview → approve
src/components/ConnectionCard.tsx, ActionPreview.tsx
Dockerfile, nginx.conf, .dockerignore, .env.example
```

**Added — root:** `docker-compose.yml`, `GOOGLE_AUTOMATION_HUB.md` (this file).

---

## 3. Database migrations added

`backend/migrations/versions/0001_initial.py` creates 5 tables:

| Table | Purpose | Key columns |
|---|---|---|
| `users` | app users (no passwords) | `google_subject_id`, `email`, `display_name`, `avatar_url`, `last_login_at` |
| `connected_accounts` | per-user OAuth grant | `provider`, `provider_account_id`, `granted_scopes`, `connection_status`, **`encrypted_refresh_token`**, `token_expiry` |
| `automation_workflows` | saved automations | `name`, `natural_language_goal`, `enabled`, `trigger_type`, `trigger_config`, `action_config` |
| `automation_runs` | run history | `status`, `input_summary`, `output_summary`, `error_message` |
| `audit_logs` | redacted action trail | `action_name`, `connector`, `request_summary`, `result_summary`, `confirmation_required`, `confirmed_by_user` |

Apply with `flask --app wsgi db upgrade` (the Docker entrypoint runs this automatically).

---

## 4. APIs and routes added (23)

```
GET    /api/health                                   config + feature-flag status
GET    /api/auth/login/google                        start "Continue with Google"
GET    /api/google/oauth/callback                    single OAuth callback (sign-in + connect)
POST   /api/auth/logout
GET    /api/auth/me

GET    /api/connections                              all connection cards + status
GET    /api/connections/<service>/capabilities
POST   /api/connections/<service>/connect            incremental consent URL
POST   /api/connections/<service>/disconnect         forget that service's scopes
POST   /api/connections/account/revoke               revoke grant + delete tokens

GET    /api/automation/tools                          tool catalog (read/write + schema)
POST   /api/automation/interpret                      NL → suggested tools
POST   /api/automation/execute                        read=run; write=preview
POST   /api/automation/approve                        execute approved write
GET    /api/automation/workflows                      (GET/POST)
GET|PATCH|DELETE /api/automation/workflows/<id>
GET    /api/automation/workflows/<id>/runs
POST   /api/automation/workflows/<id>/run

GET    /api/audit/logs                                user's own audit entries

POST   /api/maps/search | /api/maps/directions | /api/maps/distance-matrix
GET    /api/maps/static-map                           server-proxied map image (key hidden)
```

---

## 5. Google Cloud Console setup checklist

1. Create / select a project at <https://console.cloud.google.com>.
2. **OAuth consent screen** → User type **External** → fill app name (`GOOGLE_APP_NAME`),
   support email, developer email. Save (it starts in **Testing**).
3. Add **test users** (your Google accounts) while in Testing mode.
4. **Enable APIs** (see §6).
5. **Credentials → Create credentials → OAuth client ID → Web application.**
   - Authorized redirect URIs: add the URLs in §7.
   - Copy the **Client ID** and **Client secret** into `backend/.env`.
6. **Credentials → Create credentials → API key** for Maps. **Restrict** it:
   - Application restriction: HTTP referrers (or none for server-side use here).
   - API restriction: Places API (New), Routes API, Geocoding API, Maps Static API.
   - Put it in `GOOGLE_MAPS_API_KEY` (server-side only).
7. Add the **scopes** you intend to use on the consent screen (Calendar, Tasks, People,
   Gmail). Gmail scopes are **restricted** (see §13).
8. Generate the encryption key:
   `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
   → `GOOGLE_TOKEN_ENCRYPTION_KEY`.

---

## 6. Required APIs to enable

- **Gmail API** (Gmail)
- **People API** (Contacts)
- **Google Calendar API** (Calendar **and** Meet — Meet links are created via Calendar)
- **Google Tasks API** (Tasks)
- **Places API (New)**, **Routes API**, **Geocoding API**, **Maps Static API** (Maps)

---

## 7. Required OAuth redirect URLs

Add **exactly** these to the OAuth client's Authorized redirect URIs:

- Local: `http://localhost:5000/api/google/oauth/callback`
- Production: `https://YOUR_BACKEND_DOMAIN/api/google/oauth/callback`

The backend only ever uses the server-configured `GOOGLE_OAUTH_REDIRECT_URI`; it never
trusts a client-supplied redirect.

---

## 8. Required environment variables

See `backend/.env.example` (copy to `backend/.env`). Required to boot fully:
`GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `GOOGLE_OAUTH_REDIRECT_URI`,
`GOOGLE_TOKEN_ENCRYPTION_KEY`. Plus: `DATABASE_URL`, `SECRET_KEY`, `APP_JWT_SECRET`,
`GOOGLE_MAPS_API_KEY`, `GOOGLE_APP_NAME`, `GOOGLE_ALLOWED_ORIGINS`,
`GOOGLE_AUTOMATION_ENABLED`, `GOOGLE_MCP_ENABLED`, `FRONTEND_URL`, cookie + rate-limit
settings. `/api/health` reports any missing required value.

---

## 9. User flow (landing → first automation)

1. **Landing page** → click **Continue with Google** (no password form).
2. Google sign-in → backend verifies the ID token, creates the user, sets an **httpOnly
   session cookie**, redirects to the **Dashboard**.
3. **Dashboard** shows a card per service (Gmail, Contacts, Calendar, Tasks, Meet, Maps)
   with status + Connect / Reconnect / Disconnect.
4. Click **Connect** on a service → incremental Google consent for **only that
   service's scopes** → returns to Dashboard showing it connected.
5. Open **Automation Chat** → type an instruction (e.g. "find my unread emails") →
   **Interpret** suggests a tool.
6. **Run**: read tools return results immediately; write tools return a **preview**.
7. For writes, the **Approval required** panel shows exactly what will happen →
   **Approve & run** executes; **Reject** cancels. Every step is audit-logged.

---

## 10. Security controls implemented

- Refresh tokens **encrypted at rest** (Fernet) via `GOOGLE_TOKEN_ENCRYPTION_KEY`.
- Tokens **never** returned in any API response (`to_public_dict` excludes them) and
  **never** stored in browser localStorage — auth is an httpOnly cookie only.
- **Redaction** of tokens, secrets, bearer headers, API keys, and email bodies/snippets
  from audit logs (`audit_service`).
- **OAuth CSRF**: `state` is a Fernet-encrypted, TTL-bounded blob (unforgeable); the
  PKCE `code_verifier` travels inside it, never in plaintext.
- **PKCE (S256)** on every authorization request.
- **Least-privilege / incremental** scopes: connecting a service requests only that
  service's scopes; Gmail scope only when Gmail is connected, etc.
- **Redirect URI** is server-fixed and validated by Google's exact-match.
- **Rate limiting** on OAuth and automation endpoints (Flask-Limiter).
- **Ownership checks** on every account / workflow / run / audit access; connect flow
  rejects session/state user mismatch.
- **Mandatory confirmation** for all write actions (send email, create/edit/delete
  contact, create/cancel event, create/complete/delete task, create meeting).
- **Disconnect** removes the stored scopes; full revoke deletes the encrypted token and
  calls Google's revoke endpoint.
- MCP server reuses the same policy engine, never accepts Google tokens from clients,
  and is locked to a single authenticated user.

---

## 11. Tests run and results

Framework: **pytest** (38 tests, SQLite in-memory, Google APIs mocked).

```
$ cd backend && python -m pytest
38 passed
```

Coverage maps to the required scenarios: OAuth callback validation + invalid-state
rejection + session-mismatch (`test_oauth.py`); token encrypt/decrypt + tamper
(`test_crypto.py`); refresh + expired/invalid_grant + revoke (`test_token_manager.py`);
Gmail read + audit-redaction, Calendar free/busy, create-event & create-task & Meet
preview→approval, Maps search + not-configured (`test_connectors.py`); user isolation +
missing scope + workflow ownership + audit isolation (`test_isolation.py`); connect
returns scoped URL, per-service & full disconnect cleanup, auth required, health
(`test_connections_api.py`); interpret/execute/approve + workflow CRUD
(`test_automation_api.py`); existing TS server intact (`test_existing_project.py`).

---

## 12. Existing features verified unchanged

- No existing file was modified. The original `package.json`, `src/index.ts`,
  `scripts/google-oauth.ts`, `tsconfig.json`, and `README.md` are byte-for-byte intact.
- `tests/test_existing_project.py` asserts those files exist and that the original
  package identity/scripts (`name: google-calendar-automation-mcp`, `oauth`/`build`)
  are unchanged, and that the new platform lives only under `backend/` and `frontend/`.
- The original `npm run build` / `npm run oauth` / `npm test` flows are unaffected.

---

## 13. Remaining Google OAuth verification / production requirements

- While the consent screen is in **Testing**, only added test users can sign in (≤100),
  with an "unverified app" warning. Fine for development.
- **Going public requires OAuth verification.** Calendar, Tasks, People scopes are
  **sensitive** (brand/verification review). **Gmail** scopes are **restricted** →
  verification **plus an annual third-party CASA security assessment** (cost + time).
  Defer Gmail if you want to avoid CASA initially.
- Publish a **privacy policy** and **terms** URL on the consent screen; list only the
  scopes you actually use.
- Production hardening: set `SESSION_COOKIE_SECURE=true`, real `SECRET_KEY` /
  `APP_JWT_SECRET`, a durable `RATELIMIT_STORAGE_URI` (e.g. Redis), HTTPS everywhere,
  and a referrer/IP-restricted Maps key. Maps Platform requires **billing enabled**.

---

## 14. Exact commands

**Database (local, via Docker):**
```bash
docker run --name gah-db -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=automation_hub -p 5432:5432 -d postgres:16-alpine
```

**Backend:**
```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # then fill in Google credentials + keys
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"   # -> GOOGLE_TOKEN_ENCRYPTION_KEY
flask --app wsgi db upgrade   # create tables
flask --app wsgi run -p 5000  # dev server  (or: gunicorn -b 0.0.0.0:5000 wsgi:app)
```

**Frontend:**
```bash
cd frontend
npm install
npm run dev                   # http://localhost:5173 (proxies /api -> :5000)
```

**Tests:**
```bash
cd backend && python -m pytest
```

**Everything via Docker (db + backend + frontend):**
```bash
cp backend/.env.example backend/.env   # fill it in
docker compose up --build              # frontend :8080, backend :5000, db :5432
```

**Optional MCP server:** see `backend/app/mcp/README.md`
(`GOOGLE_MCP_ENABLED=true GAH_SESSION_TOKEN=<jwt> python -m app.mcp.server`).
