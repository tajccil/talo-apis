# E1-08 · Provider-aware automation routing (Microsoft ↔ Google) + Outlook Calendar writes

> **Epic:** [E1 — Auth & Calendar Foundation](README.md) · **Priority** P1 · **Status** ✅ Implemented
> **Auth / base URL:** see [epic README](README.md#how-to-run--authenticate-shared-by-all-e1-tickets)
> **Builds on:** [E1-03 Microsoft OAuth & Graph](E1-03-microsoft-oauth-graph-calendar.md), [E1-07 Microsoft 365 services](E1-07-microsoft-graph-services.md)

---

## 1. What we built

The automation chat now **uses whichever provider the user has connected**, instead of
hard-coding Google. Previously only email picked the connected mailbox; every other
intent (calendar, tasks, contacts, meetings) went to Google and reported *"This needs
Google Calendar connected"* even when the user had connected Outlook.

Two parts:

1. **One generic provider router.** `collect_service._route_by_connection` (which replaces
   the email-only `_route_email_by_connection`) is driven by a single `_PROVIDER_TWINS`
   table pairing each Google tool with its Microsoft twin and the service that must be
   connected for each side. It routes to the connected provider; if **both** are
   connected it uses a provider cue in the message ("outlook"/"microsoft" vs
   "google"/"gmail") or asks which to use. Schema twins are generated in
   `intent_schemas._MS_TWINS` via `dataclasses.replace`, so a twin's slots and `compile()`
   are identical to its Google original (drift-proof; a test asserts every twin tool is a
   real capability).

   | Intent | Google tool | Microsoft twin | Connected-service pair |
   |---|---|---|---|
   | Send/search/unread mail | `gmail_*` | `outlook_mail_*` | `gmail` / `outlook_mail` |
   | Create/update/cancel/list event | `calendar_*` | `outlook_calendar_*` | `calendar` / `outlook_calendar` |
   | Create meeting | `meet_create_meeting` | `outlook_calendar_create_meeting` | `meet` / `outlook_calendar` |
   | Create/list/**complete/update/delete** task | `tasks_*` | `microsoft_todo_*` | `tasks` / `microsoft_todo` |
   | Create/search contact | `contacts_*` | `outlook_contacts_*` | `contacts` / `outlook_contacts` |

2. **Outlook Calendar became writeable.** It was read-only (`Calendars.Read`, only
   `list_events`). It now mirrors Google Calendar's write surface —
   `create_event` / `create_meeting` / `update_event` / `cancel_event` over Microsoft
   Graph `/me/events` — so "add an event" works on Microsoft. `create_meeting` sets
   `isOnlineMeeting`/`onlineMeetingProvider: teamsForBusiness` and returns the **Teams
   join link** (the Google Meet equivalent). The scope is now `Calendars.ReadWrite`.

Also: the **Microsoft-only** services (OneNote pages, Teams chats/teams) got their own
chat intents + router cues, so they're reachable when connected (no Google twin, so they
route directly and gate on their own connection).

**Task write parity.** Google Tasks already had complete/update/delete; **Microsoft To Do
gained `update_task` + `delete_task`** (Graph `PATCH`/`DELETE /me/todo/lists/{id}/tasks/{id}`)
so both providers match. All three now have chat intents (`complete_task` / `update_task` /
`delete_task`), which resolve the task **by title → id** (`collect_service._resolve_task_by_title`,
mirroring calendar's resolve-by-title) against the connected provider. No re-consent: the
`microsoft_todo` service already carried `Tasks.ReadWrite`.

New/changed code:
- `automation/collect_service.py` — `_PROVIDER_TWINS`, `_route_by_connection`, provider-aware event resolution.
- `automation/intent_schemas.py` — `_MS_TWINS`; OneNote/Teams intents.
- `automation/intent_router.py` — OneNote/Teams keyword cues.
- `automation/calendar_flow.py` — `resolve_event_by_title(..., provider=)`; context cache for the Outlook list twin.
- `integrations/microsoft/outlook_calendar_connector.py` — write capabilities + Graph body builder.
- `integrations/core/scope_registry.py` — `outlook_calendar` → `Calendars.ReadWrite`.

---

## 2. How to pass the parameters

Nothing changes for callers — the same `/api/automation/collect` → `/execute` (reads) /
`/approve` (writes) flow. The router picks the tool; the twin's slots match its Google
original. Outlook Calendar write params (compiled by the shared calendar schema):

- `outlook_calendar_create_event` / `create_meeting` → `{title, start(ISO), end(ISO), timezone(IANA), location?, description?, attendees?[email]}`
- `outlook_calendar_update_event` → `{event_id, title?, start?, end?, timezone?, location?}` (event resolved from title at collect time)
- `outlook_calendar_cancel_event` → `{event_id}` (resolved from title)

---

## 3. How to send requests

```bash
# Chat: with only Microsoft connected, this routes to Outlook automatically.
curl -s -X POST $BASE/api/automation/collect -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"message":"schedule a video call at 4pm tomorrow for 1 hour"}'
# -> matched, tool "outlook_calendar_create_meeting", connected true, complete once slots fill.

# Approve the write to actually create it (Teams link comes back):
curl -s -X POST $BASE/api/automation/approve -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"tool":"outlook_calendar_create_meeting","params":{...compiled payload...}}'
```

Direct tool calls: `run_read(user, "outlook_calendar_list_events", {...})`;
`prepare_write(...)` → `execute_write(user, "outlook_calendar_create_meeting", params, confirmed=True)`.

---

## 4. How to see the response (output)

`create`/`create_meeting` return `{status:"created", event_id, title, html_link, start, end}`;
`create_meeting` also returns `teams_join_url`. `update` → `{status:"updated", ...}`;
`cancel` → `{status:"cancelled", event_id}`. When both providers are connected and the
message gives no cue, `/collect` returns `{"matched":false,"reply":"clarify_provider",
"message":"You have both Google and Microsoft connected. Which should I use — Google or Microsoft?"}`.

---

## 5. How to connect this API — **including the Microsoft account setup you must do**

- **Reconnect Outlook Calendar once.** Bumping the scope from `Calendars.Read` to
  `Calendars.ReadWrite` means an existing read-only grant now reads as *disconnected*
  until reconnected — that reconnect is what grants write. Re-run
  `POST /api/connections/outlook_calendar/connect` → open the `authorization_url` →
  consent.
- **Azure app registration** must offer the delegated `Calendars.ReadWrite` permission
  (user-consentable; no admin consent needed). Supported account types must include the
  account kind being used (personal Microsoft accounts need "…and personal Microsoft
  accounts").
- **Teams caveat:** Teams chat/channel reads and sends require an **organizational
  (work/school) account with Global-Admin consent** — they do **not** work on a personal
  `outlook.com` account. Teams **meeting links** work on any account because they are
  created through the Outlook calendar (`create_meeting`), not the Teams API.
- One-intent-per-turn: a single message with two asks (mail **and** an event) runs one
  then the other on the next turn — unchanged existing behaviour.
