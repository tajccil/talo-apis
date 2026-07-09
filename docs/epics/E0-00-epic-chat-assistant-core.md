# E0 — Chat Assistant Core  ·  Epic

> **Epic** · Priority **P0** · Due **2026-08-15** · GitLab [#1](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/1)  
> **Branch for this epic:** `feature/E0-chat-assistant-core`  
> **Stories:** 2 · **Status:** ✅ Done (both stories complete, 2026-07-07)

## Stories in this epic

| Order | Ticket | Priority | Due | Week | Status | File |
|-------|--------|----------|-----|------|--------|------|
| 1 | **US-E0-API-1** Extend automation routing for weather maps calendar [#11](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/11) | P0 | 2026-07-11 | W1 | ✅ | [E0-01-extend-automation-routing-for-weather-maps-calendar.md](E0-01-extend-automation-routing-for-weather-maps-calendar.md) |
| 2 | **US-E0-API-2** Chat attachments endpoint for term-date uploads [#12](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/12) | P1 | 2026-08-15 | W6 | ✅ | [E0-02-chat-attachments-endpoint-for-term-date-uploads.md](E0-02-chat-attachments-endpoint-for-term-date-uploads.md) |

---

## Why this epic exists

TALO's elevator pitch is a chat-first assistant that unifies calendars, household context, and proactive suggestions. Epic E0 is the backbone of that pitch on the API side: it extends the existing Google-automation chat hub (`/api/automation/interpret|collect|execute|approve`, already built for Gmail/Calendar/Tasks/Contacts/Meet) so a single chat surface can also answer weather and places/maps questions and read/write calendar events with explicit approval — "one assistant for all domains" instead of siloed feature screens. It also adds the entry point for a second, later capability (Epic E8, School Term Dates): a chat attachments endpoint so a parent can upload a photo or PDF of school term dates directly in conversation, which a later story (`US-E8-API-1`) will extract structured dates from. E0 is Priority P0 because chat is TALO's primary interface, and its first story is a W1 (2026-07-11) deadline alongside the auth/calendar foundation (Epic E1).

## Child stories (talo-apis)

| iid | Title | Priority | Week |
|-----|-------|----------|------|
| #11 | [US-E0-API-1] Extend automation routing for weather maps calendar | P0 | W1 |
| #12 | [US-E0-API-2] Chat attachments endpoint for term-date uploads | P1 | W6 |

See also talo-native#1 for the native-side stories in this epic.

## Epic-level definition of done

- [ ] `US-E0-API-1` (P0, #11): weather, places/maps, and calendar queries route correctly through `/api/automation/collect`, read tools execute immediately, write tools (calendar create/update/cancel) never execute without explicit `/approve` confirmation.
- [ ] `US-E0-API-2` (P1, #12): `POST /api/chat/attachments` stores an uploaded PDF/photo and marks it `queued` for extraction, without depending on `US-E8-API-1`'s extractor existing yet.
- [ ] No P0/P1 bugs open on either child story.
- [ ] `API_DOCUMENTATION.md` reflects any new/changed request-response contracts introduced by this epic's stories.

