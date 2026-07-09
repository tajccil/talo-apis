# US-E5-API-1 · Product activity log API

> **Epic:** [E5 — Trust and Activity Log](E5-00-epic-trust-and-activity-log.md) · Priority **P1** · Due **2026-08-08**  
> **Milestone:** Phase 2 — W5 Suggestion Engine · GitLab [#30](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/30)  
> **Branch:** `feature/E5-trust-and-activity-log`  
> **Status:** ⬜ Todo

#### User story
**AS A** user
**I WANT** log of approved writes and suggestion outcomes
**SO THAT** I trust what TALO did

#### Acceptance criteria
- Given approved chat write when logged then appears in GET /api/activity
- Given suggestion accepted or completed when logged then linked by suggestion_id
- Given chat read query when not logged
- Given approved write when executed then integration audit_log entry created with request_id
- Given a user requests their activity list then only that user's entries are returned (user-scoped query, never another user's data) — per NFR "Authorization: user-scoped queries on all profile/calendar/suggestion data"
- Given more entries exist than the page size then results are paginated/limited (mirror the `GET /api/audit/logs` `limit` param convention, default 50, max 200) so the endpoint stays fast under the <800ms P95 API performance target
- Given an activity entry when serialized then no secrets/tokens/raw request bodies are included in the response (same redaction discipline as `AuditLog`)
- Given API errors occur then they return structured JSON with `request_id` per CAT 15, not bare strings

#### Context
Epic E5 (Trust and Activity Log, P1, Phase 2 / W5) exists so users can verify TALO only acted with their approval — this is the user-visible half of "write-safe automation that only acts after explicit user approval" called out in the product's Unique Selling Proposition. Functional Requirements Flow 2 ("Chat assistant with approved writes") ends with: "On approve, action executes and appears in Activity log" — this story is that log and its read API.

This is explicitly **product-facing** and **distinct from the existing `AuditLog` model** (`backend/app/models/audit_log.py`, served by `GET /api/audit/logs` in `backend/app/api/audit.py`). `AuditLog` is an internal automation audit trail (connector-level request/result summaries, confirmation flags) written by `app/integrations/core/audit_service.py` for every connector call regardless of whether it's a read or a write. The new `ActivityLog` model this story creates is a curated, user-facing history: only approved writes and suggestion outcomes, written specifically for the "what did TALO do for me" screen (native `US-E5-NAT-1` / `profile.tsx` Activity tab). Do not extend `AuditLog` to serve this — build a separate model and endpoint, and have the write path that creates an `ActivityLog` entry also continue to go through the existing `audit_service.py` so the internal `AuditLog` entry (with `request_id`) still gets created as today. The two logs coexist; this story adds the second one.

Depends on `US-E4-API-1` (`talo-apis#25`, suggestions model and lifecycle API) for the `suggestion_id` linkage in acceptance criteria — a suggestion accepted/completed should produce an `ActivityLog` entry linked back to it.

#### Current codebase state
- `backend/app/models/audit_log.py::AuditLog` exists (internal audit trail) — see Context above, do not conflate.
- `backend/app/api/audit.py::audit_bp` (`/api/audit`, `GET /logs`) exists as the closest structural precedent: `Blueprint`, `@login_required`, `.objects(user_id=str(g.current_user.id)).order_by("-created_at").limit(limit)`, `to_public_dict()` per entry. This story's `GET /api/activity` should follow the exact same shape.
- **No `activity_log` model exists yet for product-facing entries** — this story creates it (`backend/app/models/activity_log.py::ActivityLog`).
- **Blocked on `US-E4-API-1`** (`talo-apis#25`, suggestions model): if it hasn't landed yet, the `suggestion_id` field on `ActivityLog` should still exist (nullable `StringField`) and the write helper should accept an optional `suggestion_id` — do not fake a suggestion lookup or invent suggestion data. Land the model and the `GET /api/activity` read path regardless; only the actual call sites that log a suggestion outcome are blocked until the suggestion lifecycle exists.
- No blueprint registration exists for `/api/activity` yet — must be added to `backend/app/__init__.py::_register_blueprints` (see how `audit_bp` is registered there today).
- The write path ("approved chat write" logging) hooks into wherever chat-approved writes execute. As of this codebase map, chat write execution flows through `backend/app/automation/` (`intent_router.py`, `collect_service.py`, `workflow_service.py`) and connector calls in `backend/app/integrations/`, with `audit_service.py` already recording every call into `AuditLog`. This story adds a second, narrower write into `ActivityLog` alongside that existing call — same call site, one additional `ActivityLog.create_from_write(...)`-style helper call, not a rewrite of the automation pipeline.

#### Scope
- In scope: new `ActivityLog` MongoEngine model; a helper/service function to write an entry when (a) an approved chat write executes successfully, or (b) a suggestion transitions to `accepted`/`completed`; `GET /api/activity` read endpoint (list, user-scoped, paginated); registering the new blueprint.
- Out of scope: rewriting or replacing `AuditLog`/`audit_service.py`; any UI (native `US-E5-NAT-1` handles that); suggestion lifecycle itself (`US-E4-API-1`) — this story only consumes/links to a `suggestion_id`, it does not build accept/dismiss/snooze; logging read-only chat queries (explicitly excluded by acceptance criteria — "Given chat read query when not logged").
- Do not log failed/rejected writes as successful activity — only entries the user would recognize as "TALO did X for me" (successful, approved writes and suggestion accept/complete outcomes).

#### Technical approach
- New file `backend/app/models/activity_log.py`:
  ```python
  class ActivityLog(Document):
      meta = {
          "collection": "activity_logs",
          "indexes": ["user_id", "-created_at"],
      }

      user_id = StringField(required=True)
      activity_type = StringField(required=True, max_length=50)  # e.g. "chat_write", "suggestion_accepted", "suggestion_completed"
      title = StringField(required=True, max_length=255)          # short human-readable summary, e.g. "Calendar event created"
      description = StringField()                                  # optional longer detail, redacted like AuditLog.result_summary
      suggestion_id = StringField(null=True)                       # links to Suggestion when activity_type starts with "suggestion_"
      source = StringField(max_length=50)                          # e.g. "chat", "suggestion_engine"
      created_at = DateTimeField(default=utcnow)

      def to_public_dict(self) -> dict:
          return {
              "id": str(self.id),
              "activity_type": self.activity_type,
              "title": self.title,
              "description": self.description,
              "suggestion_id": self.suggestion_id,
              "source": self.source,
              "created_at": self.created_at.isoformat() if self.created_at else None,
          }
  ```
  Add `ActivityLog` to `backend/app/models/__init__.py`'s imports and `__all__`, matching how `AuditLog`/`AutomationRun`/etc. are aggregated there.
- New file `backend/app/api/activity.py`:
  ```python
  activity_bp = Blueprint("activity", __name__, url_prefix="/api/activity")

  @activity_bp.get("")
  @login_required
  def list_activity():
      limit = min(int(request.args.get("limit", 50) or 50), 200)
      entries = ActivityLog.objects(user_id=str(g.current_user.id)).order_by("-created_at").limit(limit)
      return jsonify({"activity": [entry.to_public_dict() for entry in entries]})
  ```
  Register `activity_bp` in `backend/app/__init__.py::_register_blueprints`, alongside `audit_bp`.
- Write-side helper, e.g. `backend/app/models/activity_log.py::ActivityLog.record(user_id, activity_type, title, description=None, suggestion_id=None, source=None)` classmethod (or a thin `activity_service.py` if the automation write path needs more than a one-liner) — call this from the existing chat-approved-write execution path (wherever `automation/collect_service.py` / `workflow_service.py` confirm a write succeeded and the existing `audit_service.py` call already fires) and from the suggestion lifecycle transition handlers once `US-E4-API-1` lands (guard with a `# TODO(US-E4-API-1)` if that story isn't merged yet — don't stub fake suggestion data).
- Response contract for `GET /api/activity`:
  ```json
  {
    "activity": [
      {
        "id": "665f...",
        "activity_type": "chat_write",
        "title": "Calendar event created",
        "description": "Client meeting, Tue 10am",
        "suggestion_id": null,
        "source": "chat",
        "created_at": "2026-08-08T09:00:00+00:00"
      }
    ]
  }
  ```
  This is the exact shape native's `lib/api/activity.ts` (`US-E5-NAT-1`) will consume — keep it stable.
- Structured errors per CAT 15: reuse existing error-handling pattern in `app/__init__.py::_register_error_handlers` (401 unauthorized from `login_required` already returns `{"error": "unauthorized"}`; no new error branch needed unless validation is added later).

#### Test plan
New file `backend/tests/test_activity_api.py`, pytest + mongomock, using existing `conftest.py` fixtures (`app`, `client`, `make_user`, `auth_headers`):
- `test_list_activity_requires_auth` — no `Authorization` header → 401.
- `test_list_activity_empty_for_new_user` — no entries seeded → 200, `{"activity": []}`.
- `test_list_activity_returns_only_own_entries` — seed `ActivityLog` for two different users, assert only the requesting user's entries come back (proves user-scoping).
- `test_list_activity_ordered_newest_first` — seed entries with different `created_at`, assert response order.
- `test_list_activity_respects_limit_and_max` — seed >50 entries, assert default limit 50; pass `?limit=500`, assert capped at 200 (mirrors `test_automation_api.py` style assertions).
- `test_activity_record_creates_entry_for_suggestion_outcome` — call `ActivityLog.record(...)` directly with a `suggestion_id`, assert it round-trips via `GET /api/activity` with `suggestion_id` populated.
- `test_chat_read_query_does_not_create_activity_entry` — exercise a read-only automation/chat call (e.g. via `client.post("/api/automation/interpret", ...)` as in `test_automation_api.py`) and assert `ActivityLog.objects.count() == 0` afterward.

#### Manual verification
```bash
### No auth -> 401
curl -i http://localhost:5000/api/activity
### Expect 401 {"error": "unauthorized"}

### Authenticated, empty history
curl -H "Authorization: Bearer $TOKEN" http://localhost:5000/api/activity
### Expect 200 {"activity": []}

### After an approved chat write executes (e.g. via /api/automation/execute or /api/automation/approve)
curl -H "Authorization: Bearer $TOKEN" http://localhost:5000/api/activity
### Expect 200 with one entry, activity_type "chat_write", title populated

### Pagination cap
curl -H "Authorization: Bearer $TOKEN" "http://localhost:5000/api/activity?limit=1000"
### Expect at most 200 entries returned
```

#### Definition of done
- [ ] All acceptance criteria above pass (automated tests green)
- [ ] `API_DOCUMENTATION.md` updated with a new `## Activity Log API` section (or appended near section 11 "Audit Log API") documenting `GET /api/activity`: Auth required: Yes, query params table (`limit`, default 50, max 200), Response JSON block — following the exact convention used for `### GET /api/audit/logs`
- [ ] `ActivityLog` clearly distinguished from `AuditLog` in code comments/docstring so future contributors don't merge them
- [ ] No P0/P1 bugs open
- [ ] MR targets `stage`, branch `feature/30-activity-log-api`

#### Details
| Field | Value |
|-------|-------|
| Epic | E5 — Trust and Activity Log |
| Repo | talo-apis |
| Week | W5 |
| Deadline | 2026-08-08 |
| Phase 2 features | 6 |
| Dependencies | US-E4-API-1 (talo-apis#25) |
| Deliverables | activity_log model; GET /api/activity |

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
- [ ] Committed on branch `feature/E5-trust-and-activity-log` and pushed to GitLab
- [ ] Ticket [#30](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/30) status updated

