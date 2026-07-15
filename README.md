# Google Automation Hub

Google Automation Hub is a local full-stack app for connecting Google services
and running safe automations from natural language.

The app has:

- A Flask backend for OAuth, sessions, connected accounts, token storage, API
  calls, audit logs, and automation execution.
- A React/Vite frontend for sign-in, service connection cards, and the
  Automation Chat.
- An optional TypeScript MCP server from the original Calendar automation work.

Write actions are intentionally safe: Gmail sends, draft creation, Calendar
changes, Tasks changes, Contacts changes, and Meet creation all go through a
preview first. Nothing is written until the user clicks the final approval
button.

## Recent Updates

- Reworked the project from Calendar-only MCP into a fuller Google Automation
  Hub with a web frontend and Flask backend.
- Added Google sign-in with server-side OAuth, PKCE, encrypted state, and an
  httpOnly app session cookie.
- Added connection cards for Gmail, Contacts, Calendar, Tasks, Meet, Maps, and
  Weather.
- Added incremental OAuth for user data services. Each connected service asks
  only for its own scopes.
- Added safer OAuth config checks. If `GOOGLE_OAUTH_CLIENT_ID` or another
  required setting is missing, the backend returns a clear
  `oauth_not_configured` error instead of sending the browser to a broken Google
  login URL.
- Added a landing-page backend status check. The page now shows whether
  `/api/health` is reachable and whether OAuth config is ready.
- Added clearer sign-in progress messages: the UI shows when it is calling
  `/api/auth/login/google` and when it is redirecting to Google.
- Added Automation Chat for natural language requests.
- Added optional Gemini assist for interpreting natural language into tool
  names and JSON parameters. If no Gemini key is configured, the app falls back
  to deterministic keyword routing.
- Added an auto-growing Automation Chat text box. It expands while typing and
  shows an internal vertical scroll bar for long prompts.
- Clarified the write-action safety flow in the UI: write tools now say
  "preview then approve", the first button says "Preview action", and the final
  panel says "Review before sending".
- Added server-side Maps and Weather support through `GOOGLE_MAPS_API_KEY`.
  These do not use per-user OAuth.
- Expanded `.gitignore` so env files, Google credentials, tokens, local DBs,
  build output, virtualenvs, and `node_modules` stay out of Git.

## What The App Can Do

### Gmail

- Search messages.
- List unread messages.
- Read message details.
- Create drafts after approval.
- Send email after approval.

### Contacts

- Search/list contacts.
- Create, update, or delete contacts after approval.

### Calendar and Meet

- List events and free/busy data.
- Create, update, or cancel events after approval.
- Create Google Meet links through Calendar event conference data.

### Tasks

- List task lists and tasks.
- Create, update, complete, or delete tasks after approval.

### Maps and Weather

- Search places.
- Get place details.
- Get directions and distance matrix data.
- Get current weather and forecast.
- Uses a server API key, not a user's OAuth account.

## Project Structure

```text
backend/
  app/
    auth/                  Google sign-in and app sessions
    api/                   REST routes for connections, automation, maps, audit
    automation/            tool registry, intent routing, execution policy
    integrations/
      core/                permissions, token manager, crypto, audit helpers
      google/              Gmail, Contacts, Calendar, Tasks, Meet, Maps, Weather
    models/                MongoEngine documents
    mcp/                   optional backend MCP interface
  requirements.txt
  .env.example

frontend/
  src/
    pages/                 Landing, Dashboard, Automation Chat
    components/            Connection cards and write-action preview
    auth/                  user/session context
    api/                   fetch wrapper
  package.json
  .env.example

src/, scripts/, test/
  Original TypeScript MCP Calendar automation server.
```

## Local Web App Setup

### 1. Install backend dependencies

From the repo root:

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r backend/requirements.txt
```

### 2. Create backend env file

```bash
cp backend/.env.example backend/.env
```

Generate a token encryption key:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Put that value in:

```env
GOOGLE_TOKEN_ENCRYPTION_KEY=...
```

The app stores data in MongoDB. Point it at your local MongoDB instance:

```env
MONGODB_URI=mongodb://localhost:27017/automation_hub
```

### 3. Configure Google OAuth

In Google Cloud Console:

1. Create or select a project.
2. Configure the OAuth consent screen.
3. Use app type `External` while testing.
4. Add your Gmail address under test users.
5. Create an OAuth client ID of type `Web application`.
6. Add this authorized redirect URI:

```text
http://localhost:5000/api/google/oauth/callback
```

Add these to `backend/.env`:

```env
GOOGLE_OAUTH_CLIENT_ID=...
GOOGLE_OAUTH_CLIENT_SECRET=...
GOOGLE_OAUTH_REDIRECT_URI=http://localhost:5000/api/google/oauth/callback
FRONTEND_URL=http://localhost:8080
GOOGLE_ALLOWED_ORIGINS=http://localhost:8080
```

### 4. Enable Google APIs

Enable the APIs for the services you want to use:

- Gmail API
- People API
- Google Calendar API
- Google Tasks API
- Places API (New)
- Routes API
- Geocoding API
- Maps Static API
- Weather API

Gmail scopes are sensitive/restricted. While your app is in Google testing mode,
only emails added as test users can connect. For public use, Google OAuth
verification is required.

### 5. Configure Maps and Weather

Maps and Weather do not use the signed-in user's OAuth grant. They use a
server-side API key:

```env
GOOGLE_MAPS_API_KEY=...
```

If this is blank, the dashboard will show Maps and Weather as not configured.

### 6. Optional Gemini assist

Natural-language interpretation works without Gemini, but Gemini can improve
tool selection and parameter extraction.

```env
GEMINI_API_KEY=...
GEMINI_MODEL=gemini-2.5-pro
LLM_ASSIST_ENABLED=true
DEFAULT_TIMEZONE=Asia/Kolkata
```

The Gemini key stays on the backend and is never sent to the browser.

### 7. Start MongoDB

The backend stores data in MongoDB. Make sure a MongoDB instance is running and
reachable at the `MONGODB_URI` you set above. For a quick local instance:

```bash
docker run -d --name automation-hub-db -p 27017:27017 mongo:7
```

MongoDB is schema-less, so there are no migrations to run — collections are
created automatically on first write.

### 8. Start the backend

```bash
cd /home/rizwan/mcp/backend
../venv/bin/flask --app wsgi run --host 127.0.0.1 --port 5000
```

Health check:

```bash
curl http://127.0.0.1:5000/api/health
```

### 9. Start the frontend

In another terminal:

```bash
cd /home/rizwan/mcp/frontend
npm install
npm run dev
```

Open:

```text
http://localhost:8080
```

The Vite dev server runs on port `8080` and proxies `/api` to the backend on
port `5000`.

## Docker Compose

You can also run the full local stack with Docker:

```bash
docker compose up --build
```

Ports:

- Backend: `http://localhost:5000`
- Frontend: `http://localhost:8081`
- MongoDB: `localhost:27017`

When using Docker, put the backend settings in `backend/.env`.

### Port 8081 already in use?

If `docker compose up` fails with `port is already allocated` / `address
already in use`, something else on your machine already holds 8081 (another
checkout of this repo, a different project's dev server, a CI/deploy runner
on the same host, etc.). Copy `docker-compose.override.yml.example` to
`docker-compose.override.yml` and set your own port there — it's gitignored,
so it only affects your machine and never touches the shared config, other
checkouts, or CI. See the comments in that file for the caveat around
browser-based Google/Microsoft sign-in on a non-default port.

## How The Approval Flow Works

Google OAuth permission and app approval are different.

Google OAuth permission means your Google account granted the app access to a
scope such as `gmail.send`.

App approval means the app still stops before any write action and asks you to
review the preview.

Example Gmail send flow:

1. Type a request in Automation Chat.
2. Click `Interpret`.
3. Select `gmail_send_message`.
4. Click `Preview action`.
5. Review the generated recipient, subject, and body.
6. Click `Approve & run`.
7. The email is sent.

If you stop at the preview step, nothing is sent.

## Common Errors

### Missing `client_id`

Google shows:

```text
Missing required parameter: client_id
```

This means the backend did not have `GOOGLE_OAUTH_CLIENT_ID` loaded. Check
`backend/.env`, restart Flask, and verify:

```bash
curl http://127.0.0.1:5000/api/health
```

### Access blocked: app has not completed verification

Google shows:

```text
Access blocked: app has not completed the Google verification process
```

This usually means the app is in Testing mode and the Gmail account is not in
the Google Cloud test-user list. Add the email under OAuth consent screen test
users, then try again.

### Maps or Weather not configured

The dashboard shows:

```text
Not configured on server
```

Set `GOOGLE_MAPS_API_KEY` in `backend/.env`, enable the required Maps Platform
APIs, and restart Flask.

### Write tool says preview or approval required

This is expected. Write tools are intentionally two-step operations. Click
`Preview action`, review the output, then click `Approve & run`.

### Login succeeds but the dashboard bounces back to the login page

OAuth completes, the browser reaches `/dashboard?signed_in=1`, then
`GET /api/auth/me` returns **401** and the SPA redirects to login — for both
Google and Microsoft. This is an **edge reverse-proxy** problem, not a backend
or cookie bug: the proxy in front of the SPA is not forwarding `/api/auth/me`
(and other post-login endpoints) to the backend, so it answers them itself with
a 401. Confirm with `curl -sD - https://<your-domain>/api/auth/me | grep -i server`
— if it shows `Apache`/the web server instead of `gunicorn`/`nginx`, the request
never reached the app. Fix: forward the **entire** `/api/` path to the backend
with one catch-all rule. See [docs/EDGE_PROXY.md](docs/EDGE_PROXY.md).

## API Overview

Important endpoints:

```text
GET    /api/health
GET    /api/auth/login/google
GET    /api/google/oauth/callback
POST   /api/auth/logout
GET    /api/auth/me

GET    /api/connections
POST   /api/connections/<service>/connect
POST   /api/connections/<service>/disconnect
POST   /api/connections/account/revoke

GET    /api/automation/tools
POST   /api/automation/interpret
POST   /api/automation/execute
POST   /api/automation/approve

POST   /api/maps/search
POST   /api/maps/directions
POST   /api/maps/distance-matrix
GET    /api/maps/static-map
```

## Tests And Builds

Backend tests:

```bash
cd /home/rizwan/mcp
venv/bin/pytest backend/tests
```

Frontend build:

```bash
cd /home/rizwan/mcp/frontend
npm run build
```

Original TypeScript MCP server build/test:

```bash
cd /home/rizwan/mcp
npm run build
npm test
```

## Optional Original MCP Server

The original root-level TypeScript MCP Calendar server is still present. It uses
the older `.env.example` values:

```env
GOOGLE_OAUTH_CREDENTIALS=/absolute/path/to/google-oauth-credentials.json
GOOGLE_REDIRECT_URI=http://localhost:4100/oauth2callback
GOOGLE_TOKEN_PATH=./data/google-token.json
GOOGLE_CALENDAR_ID=primary
DEFAULT_TIMEZONE=Asia/Kolkata
AUTOMATION_MODE=dry-run
```

Run the one-time OAuth helper:

```bash
npm run oauth
```

Build and run:

```bash
npm run build
npm start
```

Use `mcp-client.example.json` as a starting point for an MCP client config.

## Git And Secret Safety

The repo `.gitignore` excludes:

- `.env` files
- Google OAuth credentials and tokens
- local database files
- `node_modules`
- build outputs
- Python virtualenvs and caches
- logs

Before pushing to GitLab or GitHub:

```bash
git status
git add .
git status
git commit -m "Update Google Automation Hub"
git push
```

Do not commit real credentials, tokens, API keys, or local database files.

# how to run the aplication with the commands
cd /home/rizwan/mcp/backend && ../venv/bin/flask --app wsgi run --host 127.0.0.1 --port 5000

||

source ../venv/bin/activate
flask --app wsgi run --host 127.0.0.1 --port 5000



cd /home/rizwan/mcp/frontend && npm run dev
