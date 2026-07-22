# Chat Conversation Engine — Automation Routing, Contacts & Calendar Follow-ups

Engineering reference for the work done on the chat/automation pipeline
(`backend/app/automation/*`) that makes the assistant behave conversationally:
route to the right tool by domain, resolve people and events from context,
edit contacts, and answer calendar follow-ups. Frontend rendering lives in
`frontend/src/pages/AutomationChat.tsx`.

Related commits: `0b9d221`, `b357f12`, `7926211`, `7ca0f8e`.

---

## 1. Pipeline overview

Every chat turn goes through `collect_service.collect()` → `_collect_impl()`:

```
message ─▶ recover pending confirm / calendar memory
        ─▶ cancellation? ─▶ read-only event question? (change/detail)
        ─▶ mid-collection (resume a pending workflow) OR fresh routing
              fresh: _detect_tool(message) ─▶ _route_detected_tool(...)
        ─▶ field extraction ─▶ attendee gate ─▶ complete? ─▶ execute inline
```

`_detect_tool()` is the router. Order (first match wins):

1. Intent plan / clarify domain
2. `status_check` ("did you send it?")
3. `connection_status` ("is my Outlook connected?")
4. **`domain_router.classify()` — Tasks / Contacts / Email (see §2)**
5. `knowledge_query` (recall, feature-gated)
6. `daily_overview` ("what do I have today")
7. Reminder vs task/event binding
8. **Destination-aware travel** (`destination_travel.extract_destination_phrase` → `travel_plan_trip`) — beats casual calendar "I'm going to …"
9. calendar classifier (`calendar_flow.classify_calendar_intent`)
10. keyword router (`intent_router.route`) + LLM assist

Conversation memory is threaded through the client `state.calendar_context`
**and** persisted server-side on the `Conversation` document, so follow-ups
survive a dropped `state` (see §5).

---

## 2. Domain-priority routing  (`domain_router.py`)

**Problem.** The calendar classifier ran before Contacts/Email, so a broad
calendar rule stole them — "delete the Rizwan **contact**" became a calendar
cancel; "email Bob a **reminder**" became a calendar reminder.

**Fix.** `domain_router.classify(message)` names the message's domain *before*
the calendar classifier and enforces a hierarchy:

| Domain | Signals |
|---|---|
| **Contacts** | `contact`/`contacts`/`address book`; `<name>'s number/email`; `number/email of <name>`; edit-verb + field (`update … mobile`); `look up <digits>` |
| **Email** | `send/compose/draft/reply/forward` + mail noun; mail-as-verb (`email Bob …`); `inbox`/`unread`/`gmail`/`my emails` |
| **Calendar / Tasks / other** | returns `None` → the existing pipeline handles them **unchanged** |

Only Contacts and Email are claimed (they were the ones being stolen); Calendar
and Tasks deliberately defer to the proven existing classifiers, keeping the
regression surface small. In `_detect_tool`, a Contacts result → `_route_contact_tool`,
an Email result → `_route_email_tool` (which reuses `intent_router`'s tested
send-vs-unread-vs-search rules).

Reminders are protected: an explicit mail send wins over a "reminder" cue, but a
genuine "remind me to check my mail" defers to the calendar pipeline.

---

## 3. Entity extraction  (`slot_filler.extract_person_query`)

**Problem.** Contact search used a filler blocklist, so "is there any contact
with the Rizwan" searched the near-whole sentence ("there any with rizwan").

**Fix.** A shared extractor: **email → phone → capitalised proper-noun run →
filler-strip fallback**, ignoring a shared non-name-word set. Returns the entity
only (`"Rizwan"`, `"john@x.com"`, `"98765 43210"`) or empty for a list request.
Reused by contact search (and available to attendee resolution). Combined with
the domain router (which gates non-contact sentences), a literal instruction is
never sent as a contact query.

---

## 4. Contacts

Real-address-book only — Google Contacts + Outlook Contacts, **never** email
senders / calendar attendees / the Person DB (`_gather_contacts`).

- **Filtering** — automated/notification/mailer-daemon/no-reply/calendar-resource
  and `group.calendar.google.com` addresses are excluded (`_is_non_contact_address`,
  reusing `sender_resolution_service._is_automated_address`).
- **Phone** — connectors expose a type-prioritised primary phone (mobile → cell →
  iPhone → main → work → home); `_normalize_phone` strips separators for search.
- **List** (`contacts_list`) — merged, de-duplicated by email, sorted by name,
  each row Name / Email / Mobile (or "Not available").
- **Search** (`contacts_search`) — matches name/first/last/nickname/email/
  normalized-phone, ranked exact-first, with a clear "no match — searched by
  name, email and phone" message.
- **Update / delete** (`contacts_write`) — resolves the **named** contact against
  the address book, parses the change (email/phone/name) for updates, and
  executes on the contact's own provider. Both providers supported: Outlook
  Graph `update_contact`/`delete_contact` (`PATCH`/`DELETE /me/contacts/{id}`)
  were added for parity with Google People. A multi-match asks the user to
  disambiguate; an unknown name is reported, never guessed.

---

## 5. Calendar follow-ups & event memory

**Event context persistence.** After a create/update the event is remembered
(`last_created_event`/`last_updated_event`) in `calendar_context`, which is now
**persisted server-side** (`Conversation.calendar_context`) — so a follow-up
resolves the just-created event even after the terminal executed-write turn that
the frontend doesn't round-trip.

**Follow-up modifications keep the same event (never a new create).** With an
event in memory, `_follow_up_calendar_intent` routes:

- `add/invite <name>` → add attendee (name extracted, filler stripped)
- `remove <name>` → remove attendee (roster-scoped resolution)
- `move it to 5pm` / `change it to tomorrow` → reschedule
- `cancel the meeting` → cancel

on the event's own provider. A single **high-confidence exact** attendee match is
auto-added on a follow-up; ambiguous matches still confirm.

**Change summaries (`action_summary`).** Create/update/delete replies diff the
before vs after event and report only changed fields — e.g.
`Time: 6:45 PM–7:00 PM → 8:00 PM–9:00 PM`, `Added attendee: …` — plus the current
event. Times are formatted from the event's **offset-aware datetime**, never a
re-parsed display string (fixes 6:45 PM shown as AM). The before/after snapshot
is stored (`last_change`) so "what did you change?" answers from it.

**Read-only event questions never modify.** "what did you change?",
"what are the updated timings?", "show the event details" are answered from the
snapshot / a live read (`event_changes` / `event_details`) and **never** invoke
`calendar_update_event`.

---

## 6. Attendee resolution

`sender_resolution_service` resolves a bare name → email for calendar attendees,
ranked contacts-first (Google exact → partial → Microsoft → directory/Person DB
→ mail), filtering automated addresses, with fuzzy matching (Shruthi/Sruthi/
Shruti) and **never fabricating** an email — a no-match asks for the address.
The mail-search path (`include_contacts=False`) is unchanged.

---

## 7. Response contract additions (for the frontend)

No HTTP request params changed. New `reply` kinds on `matched:false` prose turns
(each carries a ready `message`; unknown kinds fall back to showing `message`):

| `reply` | Meaning |
|---|---|
| `contacts_list` | full address book (`result.contacts`, `display:"contact_list"`) |
| `contacts_search` | ranked search matches (`result.contacts`) |
| `contacts_write` | contact update/delete confirmation |
| `calendar_read` | "who am I meeting today" listing |
| `event_details` / `event_changes` | read-only event detail / change summary |

Executed writes return `matched:true, executed:true` with a `summary` (updates/
deletes carry the change summary) and a `success` card. `state.calendar_context`
carries the event memory (round-tripped by the client, persisted server-side).
The frontend renders `result.contacts` as name/email/phone cards
(`ContactListView`).

---

## 8. Gmail send — intentional limitation

Gmail is **read-only by design** (`gmail_connector.py`: "strictly read-only …
intelligent read-only email assistant"). Outlook Mail sends. "Send email" routes
to the Email domain and to Outlook when connected, or returns a clear read-only
message for Gmail — it is **not** a missing implementation.

---

## 9. Tests

- `tests/test_domain_routing.py` — domain classifier priority, entity extraction,
  `_detect_tool` routing, contact update/delete execution, Outlook write parity.
- `tests/test_list_contacts.py` — real-contacts-only, filtering, phone display,
  dedupe/sort, search by name/email/phone, no-match.
- `tests/test_calendar_followups.py` — event-context persistence, follow-up
  updates, confident auto-add, remove-attendee.
- `tests/test_calendar_change_summary.py` — offset-aware AM/PM, before/after diff,
  update/delete replies, read-only routing.
- `tests/test_destination_travel.py` — going-to routing, place confirm/selection,
  calendar location attach, travel_plan suggestions, decline-attach path.
- `tests/test_read_query_routing.py`, `tests/test_attendee_email_resolution.py`,
  `tests/test_attendee_resolution.py`, `tests/test_reasoning.py`.

**Full suite: 1807 passed, 1 skipped.**

---

## 10. Known limitations / roadmap (Phase 2)

- **Remembered-contact follow-up** — "show Rizwan's contact" then "update the
  email" (contact only in prior context) needs a shared last-entity memory.
- **Email status** — "did you send it?" for email (currently calendar-only).
- **Provider persistence** on mail follow-ups ("who sent that?" re-asking).
- **Entity memory** for omitted entities / pronouns across domains.
- Contact **delete** executes inline on a confident single match (no explicit
  yes/no confirm yet); multi-match disambiguation has no numbered-pick turn.
- Outlook contact writes are unit-tested for capability; the Google path has full
  end-to-end coverage.
- Contact-field parsing covers email/phone/name (not company/address).

---

## 11. Destination-aware travel  (`destination_travel.py`)

**Problem.** "I'm going to Kempegowda" / "take me to X" either skipped Places
disambiguation or never wrote a location onto a calendar event, so Daily Brief
`travel` stayed `null` even when the user clearly named a destination.

**Fix.** Chat owns collecting and confirming the destination; E3 brief only
reads the saved event location.

```
"I'm going to X"
  → Places search (locationBias when live coords exist)
  → place_confirm (1 high-confidence) | place_selection (ambiguous; never guess)
  → optional event_location_confirm / event_selection (upcoming events w/o location)
  → calendar_update_event (confirmed=true) when user attaches
  → travel_planner.plan_travel → reply travel_plan + suggestions
```

| Reply | Meaning |
|---|---|
| `place_confirm` | "Did you mean …?" |
| `place_selection` | Numbered Places candidates |
| `event_location_confirm` | Attach place to one location-less upcoming event? |
| `travel_plan` | Full trip card (distance, duration, traffic, leave_by, weather, suggestions) |
| `place_not_found` | No Places hits — ask to rephrase |

State key: `calendar_context.pending_destination`. Frontend renders place
rows as tappable in `AutomationChat.tsx` and carries `state` on confirm.

**Brief:** after the location is on the event, `GET /api/brief` fills `travel`
and merges travel tips into `suggestions` (plus weather). No destination
inference inside the brief.

**Tests:** `tests/test_destination_travel.py`, `tests/test_travel_planner.py`.
**API docs:** `API_DOCUMENTATION.md` §7 *Destination-aware travel*.
