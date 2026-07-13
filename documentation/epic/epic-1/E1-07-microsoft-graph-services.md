# E1-07 · Microsoft 365 services: Contacts, To Do, OneNote, Teams

> **Epic:** [E1 — Auth & Calendar Foundation](README.md) · **Priority** P1 · **Status** ✅ Implemented (Teams is admin-consent-blocked for live use)
> **Auth / base URL:** see [epic README](README.md#how-to-run--authenticate-shared-by-all-e1-tickets)
> **Builds on:** [E1-03 Microsoft OAuth & Graph](E1-03-microsoft-oauth-and-graph-calendar-read.md) (same Entra grant, PKCE flow, token manager, circuit breaker)

---

## 1. What we built

Four new Microsoft Graph connectors on the **same single Microsoft grant** a user
already gets from E1-03. Each is read + approval-gated write, so an automation can
write back into Microsoft and it shows up natively in the user's Outlook / To Do /
OneNote / Teams apps ("write-through").

| Service (`service_key`) | Read | Write (needs approval) | Graph scopes |
|---|---|---|---|
| **Outlook Contacts** (`outlook_contacts`) | list / search / read a contact | create a contact | `Contacts.Read`, `Contacts.ReadWrite` |
| **Microsoft To Do** (`microsoft_todo`) | list task lists / list tasks | create task, complete task | `Tasks.Read`, `Tasks.ReadWrite` |
| **OneNote** (`onenote`) | list notebooks / list & search pages | create page | `Notes.Read`, `Notes.ReadWrite` |
| **Microsoft Teams** (`microsoft_teams`) | list chats / read chat messages / list teams | send chat message, send channel message | `Chat.Read`, `Chat.ReadWrite`, `ChatMessage.Send`, `Team.ReadBasic.All`, `Channel.ReadBasic.All`, `ChannelMessage.Send` |

**Everything else was already provider-agnostic**, so this was purely additive: no
change to OAuth, token refresh, permission policy, audit, or the frontend. The
services appear automatically as dashboard cards (`GET /api/connections`), as
automation/MCP tools (`<service>_<action>`), and every write is routed through the
existing preview → approval → execute gate.

New code (all under `backend/app/integrations/microsoft/`):
- `graph_client.py` — shared Graph HTTP helper (token + circuit breaker + 10s timeout + error translation) so a connector is just endpoints + normalisation.
- `outlook_contacts_connector.py`, `microsoft_todo_connector.py`, `onenote_connector.py`, `microsoft_teams_connector.py`
- scope entries in `core/scope_registry.py`; registrations in `microsoft/registry.py`; `_graph()` helper on the shared `MicrosoftConnector`.

---

## 2. How to pass the parameters

Actions are invoked through the existing automation / MCP tool layer as
`<service_key>_<action>`. Reads: `run_read(user, tool, params)`. Writes:
`prepare_write(...)` → user approves → `execute_write(..., confirmed=True)`.

Representative params (all strings unless noted; `max_results` is an int, ≤ 50):
- `outlook_contacts_search_contacts` → `{query}`; `..._create_contact` → `{given_name, surname, email, mobile_phone}`
- `microsoft_todo_list_tasks` → `{list_id?, max_results}`; `..._create_task` → `{title, body?, due?(ISO), list_id?}`; `..._complete_task` → `{task_id, list_id?}`
- `onenote_search_pages` → `{query, max_results}`; `..._create_page` → `{title, content, section_id?}`
- `microsoft_teams_read_chat_messages` → `{chat_id, max_results}`; `..._send_chat_message` → `{chat_id, content}`; `..._send_channel_message` → `{team_id, channel_id, content}`

If `list_id` / `section_id` is omitted, the connector targets the account's
**default** To Do list / default notebook section.

---

## 3. How to send requests

```bash
# Connect a service (opens Microsoft consent; incremental — keeps existing grants)
curl -s -X POST http://localhost:5000/api/connections/microsoft_todo/connect \
  -H "Authorization: Bearer $TOKEN"
# → {"requires_oauth":true,"authorization_url":"https://login.microsoftonline.com/...scope=...Tasks.Read Tasks.ReadWrite..."}

# See what a service can do
curl -s http://localhost:5000/api/connections/onenote/capabilities -H "Authorization: Bearer $TOKEN"
```

Reads and writes run through the automation/chat endpoints (`/api/automation/*`,
`/api/chat`) exactly like Gmail/Outlook Mail; a write returns a preview first and
is only performed after the user confirms.

---

## 4. How to see the response (output)

Normalised, provider-tagged shapes (never raw Graph, never secrets):

```json
// outlook_contacts_list_contacts
{ "contacts": [ {"id":"…","name":"Bob Lee","emails":["bob@x.com"],"mobile_phone":"555","provider":"microsoft"} ], "count": 1 }
// microsoft_todo_create_task (after approval)
{ "id":"…","title":"Buy milk","status":"notStarted","is_completed":false,"list_id":"…","provider":"microsoft" }
// microsoft_teams_send_chat_message (after approval)
{ "status":"sent","message_id":"…","chat_id":"19:…","provider":"microsoft" }
```

| Situation | HTTP | `error` |
|-----------|------|---------|
| Service not connected | 409 | `not_connected` |
| Connected but scope missing | 403 | `missing_scope` |
| Write attempted without approval | 412 | `confirmation_required` |
| Bad input (empty query/title, missing ids) | 400 | `integration_error` |
| Graph 4xx/5xx, timeout, or circuit open | 502 | `upstream_service_error` |

---

## 5. How to connect this API — **including the Microsoft account setup you must do**

These are **delegated** Graph permissions: they must be declared on the Azure app
registration (E1-03) before a user's consent can grant them.

**In the [Azure portal](https://portal.azure.com) → Entra ID → App registrations → your app → API permissions:**
1. **Add a permission** → **Microsoft Graph** → **Delegated permissions**.
2. Add these (search each by name and tick it):
   - Contacts: `Contacts.Read`, `Contacts.ReadWrite`
   - To Do: `Tasks.Read`, `Tasks.ReadWrite`
   - OneNote: `Notes.Read`, `Notes.ReadWrite`
   - Teams: `Chat.Read`, `Chat.ReadWrite`, `ChatMessage.Send`, `Team.ReadBasic.All`, `Channel.ReadBasic.All`, `ChannelMessage.Send`
   - (Already present from E1-03: `openid`, `email`, `profile`, `offline_access`, `Calendars.Read`, `Mail.Read`, `Mail.Send`.)
3. **Grant admin consent** (button at the top of API permissions):
   - **Contacts / To Do / OneNote are user-consentable** — an ordinary user can approve them at the consent screen; no admin step strictly required.
   - **Teams permissions REQUIRE a Global Admin** to click *Grant admin consent for <tenant>*. Until that is done, connecting Teams will fail with a consent/`AADSTS65001`-type error. If your tenant restricts user consent, the same applies to the others.
4. No new server env vars — the existing `MICROSOFT_OAUTH_*` app is reused. Redeploy is only needed to pick up the new backend code.

**Then, per user (no admin):** open the dashboard → click **Connect** on each new
card → approve on the Microsoft screen. Connections are **incremental**: connecting
To Do after Calendar keeps both on the one Microsoft grant. To revoke upstream, the
user visits <https://myaccount.microsoft.com> (Microsoft exposes no token-revocation
endpoint; the app drops its stored token on disconnect).

**"Reflect everywhere":** writes go straight to Microsoft Graph — the source of
truth — so a task/page/contact/message created here appears in the native Microsoft
apps on all the user's devices immediately. (Two-way real-time sync via Graph change
notifications/webhooks is a separate, larger follow-up.)

### Acceptance criteria — verified (`tests/test_microsoft_services.py`, 28 tests)
- ✅ four services registered as Microsoft OAuth cards; scopes drift-guarded
- ✅ read/write tools tagged correctly; every write `requires_confirmation`
- ✅ reads gated by connection (`not_connected`); writes gated by approval (`confirmation_required`)
- ✅ happy-path reads normalise; writes post the correct Graph body (contact create, To Do default-list resolution + complete, OneNote HTML page with escaping, Teams chat/channel send)
- ✅ hostile inputs raise `integration_error` (no 500s); Graph 4xx → `upstream_service_error`
- ✅ adjacent surfaces: `/api/connections` lists the new cards; `/capabilities` exposes the actions
