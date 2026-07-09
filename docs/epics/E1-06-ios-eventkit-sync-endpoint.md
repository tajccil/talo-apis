# US-E1-API-6 · iOS EventKit sync endpoint

> **Epic:** [E1 — Auth and Calendar Foundation](E1-00-epic-auth-and-calendar-foundation.md) · Priority **P0** · Due **2026-07-25**  
> **Milestone:** Phase 2 — W3 Apple + Brief v1 · GitLab [#18](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/18)  
> **Branch:** `feature/E1-auth-and-calendar-foundation`  
> **Status:** ⬜ Todo

#### User story
**AS A** iOS user
**I WANT** device calendar events synced to server
**SO THAT** Apple calendar included in brief

#### Acceptance criteria
- Given EventKit payload when POST /api/calendar/ios-sync then events stored for aggregation
- Given a re-sync of the same device events then existing rows are updated/replaced, not duplicated
- Given an EventKit payload with malformed/missing required fields then 400 with a structured error, no partial write

#### Context
iOS has no server-side OAuth calendar (Apple's iCloud Calendar API isn't used here) — the native app reads on-device EventKit and pushes events up so `calendar_aggregator.py` (`US-E1-API-5`) can include them alongside Google/Microsoft. Paired with `talo-native#17` which performs the actual EventKit read and calls this endpoint on app foreground.

#### Current codebase state
- No iOS-sync storage or endpoint exists yet. No model for "device-synced events" exists — this story adds one.
- Since these are push-based snapshots (not OAuth-fetched live), storage must be a simple replace-on-sync model, not an incremental diff — simplicity over cleverness here, this is a small pilot cohort.

#### Scope
- In scope: `POST /api/calendar/ios-sync` accepting a batch of EventKit-shaped events for the authenticated user, storing them, replacing the previous batch on each sync (full replace, not merge) to avoid stale/duplicate rows.
- Out of scope: two-way sync (write back to EventKit), background/periodic server-initiated sync (native triggers this on app foreground per `talo-native#17`, not a server cron).

#### Technical approach
- New model `backend/app/models/ios_synced_event.py::IosSyncedEvent` (MongoEngine `Document`, standard pattern: UUID `_id`, `user_id`, `title`, `start_time`, `end_time`, `location`, `created_at`/`updated_at`, `deleted_at` soft-delete per CAT 01).
- New route (add to a `calendar.py` blueprint alongside `US-E1-API-5`'s aggregator route, or a dedicated one): `POST /api/calendar/ios-sync`, `@login_required`, body `{"events": [{"title","start_time","end_time","location"}, ...]}`.
- On each sync call: soft-delete (`deleted_at = now`) all prior `IosSyncedEvent` rows for this user, insert the new batch fresh — full-replace semantics, avoids incremental-diff complexity for a small pilot cohort.
- `calendar_aggregator.py` (US-E1-API-5) must be extended to also query `IosSyncedEvent.objects(user_id=user.id, deleted_at=None)` as a third source, normalized to the same `{"id","title","start_time","end_time","location","provider":"ios"}` shape.

#### Test plan
New `backend/tests/test_ios_sync_api.py`:
- `test_ios_sync_requires_auth`
- `test_ios_sync_stores_events`
- `test_ios_sync_replaces_previous_batch_not_duplicates`
- `test_ios_sync_rejects_malformed_payload`

#### Manual verification
```bash
curl -X POST http://localhost:5000/api/calendar/ios-sync \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"events":[{"title":"School run","start_time":"2026-07-11T08:00:00Z","end_time":"2026-07-11T08:30:00Z"}]}'
### Expect 200, then GET /api/calendar/events includes this event with provider="ios"
```

#### Definition of done
- [ ] All acceptance criteria pass (automated tests green)
- [ ] `API_DOCUMENTATION.md` entry added for `POST /api/calendar/ios-sync`
- [ ] `US-E1-API-5`'s aggregator updated to include this source
- [ ] No P0/P1 bugs open
- [ ] MR targets `stage`, branch `feature/18-ios-eventkit-sync-endpoint`

#### Dependencies
- Blocks: US-E1-API-5 (calendar aggregator, needs this source wired in for full iOS coverage), talo-native#17 (EventKit read and sync)

#### Details
| Field | Value |
|-------|-------|
| Epic | E1 — Auth and Calendar Foundation |
| Repo | talo-apis |
| Week | W3 |
| Deadline | 2026-07-25 |
| Deliverables | POST /api/calendar/ios-sync |

#### Development workflow (CAT 10)
- Branch: `feature/<issue-iid>-<short-slug>` (use GitLab issue IID after creation)
- MR target: `stage` (requires approver review per CortexCraft CI/CD standard)
- Definition of done: all acceptance criteria pass; no P0/P1 bugs

#### Standards applicable
- [ ] CAT 15 (API)

---
_Assigned by **tajccil** per Phase 2 plan. Source: `talo/epics-and-stories.csv`._

---

## Definition of Done (local workflow)

- [ ] Implementation complete
- [ ] All acceptance criteria above verified
- [ ] Tests written and passing (all test cases green)
- [ ] Committed on branch `feature/E1-auth-and-calendar-foundation` and pushed to GitLab
- [ ] Ticket [#18](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/18) status updated

