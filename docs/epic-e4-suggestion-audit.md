# Epic E4 Suggestion Engine — Audit Report

**Scope:** Post-tool chat suggestion chips (`conversation_context.follow_up_suggestions` → UI chips).  
**Date:** 2026-07-22  

Brief `topSuggestion` (rule engine) and brief tip strings (`suggestions[]`) are advisory / lifecycle-only and are **not** tappable chat chips. Chat chips are the path that must execute end-to-end when tapped.

---

## Architecture (verified chain)

```
Suggestion chip text
  → user tap (AutomationChat send)
  → POST /api/automation/collect
  → domain_router / intent_router
  → planner / schema
  → tool execution
  → response + new chips
```

Catalog + filters live in `backend/app/automation/suggestion_catalog.py`.  
Emit path: `conversation_context.follow_up_suggestions`.

---

## Policy enforced

| Rule | Enforcement |
|------|-------------|
| Email read-only | Ban list + family allow-list (`_EMAIL_TOOLS` only) |
| Context isolation | Chip must resolve to same family as just-finished tool |
| Executable only | Must resolve via intent_router / contacts domain routing |
| Max 4 | `finalize_suggestions(..., limit=4)` |
| 2–5 words | Word-count gate |
| No duplicates | Stem dedupe (`Search emails` / `Find emails`) |
| LLM proposals | Filtered through the same gates (never shown raw) |

---

## Removed (unsupported or misrouted)

| Former suggestion | Why removed |
|---|---|
| Draft a reply | Email write; routed to `gmail_list_drafts` |
| Summarise these emails | Vague; re-ran search without deep-read guarantee |
| Check for a response later | Dead key `gmail_send_email` (never emitted) |
| Invite someone to it | No reliable invite intent |
| Add a Google Meet link | Misrouted to new `meet_create_meeting` |
| Email this contact | Misrouted to contact search; implies send |
| What should I wear today? | No intent |
| Am I free tomorrow? | Replaced by clearer `Find free time` |
| Mark one complete | Ambiguous without task id; replaced by `Complete task` |
| Add a new task | Renamed to `Create task` (same intent) |
| Show the multi-day forecast | Renamed to `Show the forecast` (≤5 words) |
| What's the weather right now? | Renamed to `Show current weather` |
| Show more options nearby | Renamed to `Show more nearby` |
| Find places near the destination | Renamed to `Search places nearby` |

---

## Kept / current catalog (unique phrases)

| Suggestion | Family | Maps to tool | API / capability |
|---|---|---|---|
| Show unread emails | email | `gmail_list_unread` | Gmail/Outlook list unread (READ) |
| Show today's emails | email | `gmail_search_messages` | Search `newer_than:1d` style (READ) |
| Search emails | email | `gmail_search_messages` | Search messages (READ) |
| Read latest email | email | `gmail_search_messages` | Search latest (READ) |
| Show older emails | email | `gmail_search_messages` | Search older (READ) |
| Create a new event | calendar | `calendar_create_event` | Calendar create |
| Create another event | calendar | `calendar_create_event` | Calendar create |
| Find free time | calendar | `calendar_find_free_time` | Free/busy read |
| Edit an event / Edit event | calendar | `calendar_update_event` | Calendar update |
| Delete an event / Delete event | calendar | `calendar_cancel_event` | Calendar delete |
| View today's calendar | calendar | `calendar_list_events` | List events |
| Search contact | contacts | `contacts_search_contacts` | People / Graph search |
| Create contact / Create another contact | contacts | `contacts_create_contact` | Contacts create |
| Edit contact | contacts | `contacts_update_contact` | Contacts update |
| Delete contact | contacts | `contacts_delete_contact` | Contacts delete |
| Show all contacts | contacts | `contacts_list_contacts` | Contacts list |
| Create task / Create another task | tasks | `tasks_create_task` | Tasks / To Do create |
| Complete task | tasks | `tasks_complete_task` | Tasks complete |
| Edit task | tasks | `tasks_update_task` | Tasks update |
| Delete task | tasks | `tasks_delete_task` | Tasks delete |
| Show pending tasks | tasks | `tasks_list_tasks` | Tasks list |
| Show the forecast | weather | `weather_forecast` | Weather forecast |
| Show current weather | weather | `weather_current` | Weather current |
| Get directions there | maps | `maps_get_directions` | Directions |
| Show more nearby / Search places nearby | maps | `maps_search_places` | Places search |

Outlook twin tools emit the **same chip text**; provider routing selects Outlook connectors when connected.

---

## Brief E4 `topSuggestion` (non-chip)

| Rule | Message change |
|---|---|
| `gmail_time_sensitive` | Was “awaiting a reply” → now “to review” (no reply implication) |

Accepting a `topSuggestion` still only updates suggestion status (no tool run). That is separate from chat chips.

---

## Tests

`backend/tests/test_suggestion_catalog.py`:

- Every catalog chip is executable
- Email chips are read-only
- Legacy unsupported strings absent
- Max 4, 2–5 words, no duplicates
- No cross-family mixing
- LLM write proposals filtered
- Contacts / tasks route in-family

---

## Verification commands

```bash
docker compose run --rm -v "$PWD/backend/app:/app/app" -v "$PWD/backend/tests:/app/tests" \
  backend pytest tests/test_suggestion_catalog.py -q
```
