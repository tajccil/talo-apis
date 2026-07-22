# US-E5-API-1 · Product activity log API

> **Ticket:** [E5-01](../epics/E5-01-product-activity-log-api.md) · GitLab [#30](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/30)
> **Epic:** E5 — Trust & Activity Log · **Branch:** `6-epic-e5-trust-and-activity-log`
> **Completed:** 2026-07-20 · **Status:** ✅ Done

TALO's promise is "write-safe automation that only acts after explicit user
approval." That promise only earns trust if the user can *see* what TALO did on
their behalf. This story delivers the API half of that: a product-facing
activity feed (`GET /api/activity`) recording approved chat writes and
suggestion accept/complete outcomes — deliberately separate from the internal
`AuditLog`.

- **Scope:** backend only — new `ActivityLog` model, `activity_log_service`
  write helpers + read query, `GET /api/activity`, and two additive logging
  hooks at existing choke points (connector write execution; suggestion
  accept/complete). Native UI (`US-E5-NAT-1`) is out of scope.
- **Zero-regression by design:** one new model, one new service, one new
  blueprint; the two hooks are single additive lines that never alter the
  behavior of the code they sit in. `AuditLog`/`audit_service.py` are untouched.

## The task

Build the user-facing "what did TALO do for me" log and its read API:

- record an entry when an approved chat/automation write executes successfully,
  and when a suggestion transitions to `accepted`/`completed` (linked back by
  `suggestion_id`);
- **never** record read-only queries, previews, or non-outcome suggestion
  transitions (view/dismiss/snooze/expire/archive);
- serve it via `GET /api/activity` — user-scoped, newest-first, paginated
  (`limit` default 50, max 200, mirroring `GET /api/audit/logs`);
- keep the new model clearly distinct from the existing internal `AuditLog` (do
  not extend or conflate); the existing `audit_service.py` write into `AuditLog`
  must keep firing exactly as before, alongside the new activity entry;
- CAT-15 discipline: no secrets/tokens/raw bodies in responses; errors as
  structured JSON.

## What we found

- `app/models/audit_log.py::AuditLog` already exists — an internal compliance
  trail written by `app/integrations/core/audit_service.py` for **every**
  connector call (reads, previews, and executes alike), served by
  `GET /api/audit/logs` in `app/api/audit.py`. The story is explicit: do not
  extend it to serve the product feed.
- `app/api/audit.py` is the closest structural precedent — `Blueprint`,
  `@login_required`, `.objects(user_id=...).order_by("-created_at").limit(limit)`,
  `to_public_dict()` per entry. `GET /api/activity` follows the same shape.
- There is a single choke point every approved write already funnels through:
  `BaseConnector.execute_approved_action` in
  `app/integrations/core/base_connector.py`, which already calls
  `audit_service.record(...)` after a successful execute. This is the natural
  place to add the second, narrower write — reads go through
  `execute_read_action` and previews through `prepare_write_action`, so they
  never reach it.
- The suggestion lifecycle (`US-E4-API-1`) had already landed:
  `app/services/suggestion_service.py` with `accept`/`complete` transition
  handlers — the exact call sites for suggestion-outcome logging, so no
  `# TODO(US-E4-API-1)` stub was needed.
- `app/services/erasure_service.py` picks up optional collections
  automatically, so an append-only `ActivityLog` is covered by the existing
  GDPR erasure flow without extra wiring.

## How we solved it

**New files**

- `app/models/activity_log.py` — `ActivityLog(Document)` on collection
  `activity_logs`, indexed `["user_id", "-created_at"]`. Fields: `user_id`,
  `activity_type` (max 50), `title` (max 255), `description`, `suggestion_id`
  (`null=True`, links to a `Suggestion` for suggestion outcomes), `source`,
  `created_at` (defaults to `utcnow`). `to_public_dict()` returns exactly the
  fields native's `lib/api/activity.ts` consumes. The module docstring is the
  canonical explanation of **why this is not `AuditLog`** (see below) and notes
  the model is append-only (no soft-delete; only GDPR erasure ever removes a
  row). `activity_type`/`title` are intentionally not `required` at the schema
  level so the erasure regression test can construct a bare row; the
  application-level guarantee lives in the service's function signatures.

- `app/services/activity_log_service.py` — the two narrow write paths plus the
  read query. Both writes are **best-effort**: a logging failure must never
  break the write/transition that triggered it (each wraps `.save()` in a
  `try/except` that logs a warning and swallows).
  - `record_write(user, connector_key, action, result)` — looks up
    `(connector_key, action)` in `_ACTIVITY_MAP` (calendar/tasks/contacts
    create/update/delete/complete across Google **and** Microsoft connectors)
    and is a **no-op for anything not listed**, so "don't log reads / unlisted
    writes" is structural, not a per-call-site rule. `_describe(result)` pulls a
    human name generically from `title`/`name`/`display_name`/`summary`,
    degrading to `None` (never raising) on a non-dict result.
  - `record_suggestion_outcome(user, suggestion, activity_type)` — writes a
    `suggestion_accepted`/`suggestion_completed` entry linked by
    `suggestion_id`, with the suggestion's title as description.
  - `list_activity(user, limit=50)` — this user's entries, newest first.

- `app/api/activity.py` — `activity_bp` (`/api/activity`), `@login_required`
  `GET ""`. Reads `limit` via `int_arg("limit", default=50, maximum=200,
  minimum=1)` and returns `{"activity": [entry.to_public_dict() for ...]}`.

**Existing files (additive hooks only)**

- `app/integrations/core/base_connector.py` — one line at the end of
  `execute_approved_action`, immediately after the existing
  `audit_service.record(...)` call:
  `activity_log_service.record_write(self.user, self.key, action, result)`.
  Because this runs only on a confirmed, successful execute — and is a no-op for
  unlisted `(connector, action)` pairs — reads, previews, and non-user-facing
  writes (e.g. Outlook Mail `send_message`) are naturally excluded. The
  pre-existing `audit_service.record` call is unchanged, so `AuditLog` keeps
  behaving exactly as before.
- `app/services/suggestion_service.py` — `accept` and `complete` each call
  `activity_log_service.record_suggestion_outcome(...)` after a successful
  transition. The other transitions (`view`/`dismiss`/`snooze`/`expire`/
  `archive`) deliberately do **not** — they aren't outcomes a user reads as
  "TALO did this."

### Why `ActivityLog` is separate from `app/api/audit.py` / `AuditLog`

Straight from the `activity_log.py` module docstring: `AuditLog` is an
**internal compliance trail** of *every* connector call — reads, previews, and
executes alike — with redacted JSON summaries, written by `audit_service.py`
for security-audit purposes. `ActivityLog` is a **narrower, user-facing
history**: only the things a user would recognise as "TALO did X for me" — a
completed, approved write, or a suggestion accepted/completed. The two logs
coexist and are written independently by separate call sites; the same
`execute_approved_action` records into both (audit first, activity second). The
model must never be merged into, extended from, or written by anything in
`audit_log.py`/`audit_service.py`, and vice versa. `test_auditlog_remains_unchanged`
guards that coexistence — `AuditLog`'s own model and `GET /api/audit/logs` still
work exactly as before.

## Acceptance criteria — result

- [x] Approved chat write, when logged, appears in `GET /api/activity` →
  `test_record_write_creates_entry_for_recognised_action`,
  `test_approved_calendar_create_creates_one_activity_entry` (real
  `execute_approved_action` hook end-to-end).
- [x] Suggestion accepted/completed, when logged, linked by `suggestion_id` →
  `test_record_creates_entry_for_suggestion_outcome` (asserts `suggestion_id`
  and `source == "suggestion_engine"`).
- [x] Chat read query not logged →
  `test_chat_read_query_does_not_create_activity_entry`,
  `test_gmail_read_action_creates_no_activity_entry`,
  `test_record_write_is_a_noop_for_unrecognised_actions`.
- [x] Approved write still creates the integration `AuditLog` entry (with
  `request_id`) alongside → `test_auditlog_remains_unchanged` (audit path
  untouched; the `audit_service.record` call in `execute_approved_action` is
  unchanged).
- [x] User-scoped — only the caller's entries returned →
  `test_returns_only_own_entries`.
- [x] Paginated / limited (default 50, max 200) →
  `test_respects_limit_and_max` (default caps at 50; `?limit=1000` caps at 200),
  plus `test_limit_param_edge_cases` for `0`/negative/unparseable/blank.
- [x] Newest first → `test_ordered_newest_first`.
- [x] No secrets/tokens/raw bodies serialized → `to_public_dict()` returns only
  scalar summary fields; `_describe` only lifts a short human name, and
  descriptions degrade to `None` on odd input
  (`test_record_write_handles_a_non_dict_result_gracefully`,
  `test_record_suggestion_outcome_handles_a_titleless_suggestion`).
- [x] Errors structured / auth enforced → `test_requires_auth` (401 from
  `login_required`); empty history returns `{"activity": []}`
  (`test_empty_for_new_user`).
- [x] Only accept/complete are outcomes; view/dismiss/snooze/expire/archive are
  silent → `test_view_dismiss_snooze_expire_archive_never_create_activity_entries`.
- [x] Unlisted write action (e.g. Outlook Mail send) not logged →
  `test_unrecognised_write_action_creates_no_activity_entry`.

## Tests

`backend/tests/test_activity_api.py` — **24 tests, all green.** Coverage spans
the read API (auth, scoping, ordering, limit clamping/edge cases), the two
service write helpers directly, the real `execute_approved_action` hook
end-to-end across Google and Microsoft calendar/tasks/contacts connectors, the
read-never-logged and unlisted-write-never-logged guarantees, the
accept/complete-only suggestion outcome rule, and `AuditLog` non-regression.

```
cd backend && python -m pytest tests/test_activity_api.py -p no:cacheprovider -p no:warnings
24 passed in 1.81s
```

## Notes / follow-ups

- `record_write` fires from the connector choke point on every confirmed,
  successful execute — it is the write path itself, not a per-flow integration,
  so any future connector write only needs an `_ACTIVITY_MAP` entry to appear in
  the activity feed.
- The feed is intentionally minimal for W5 (list + limit). Cursor pagination,
  filtering by `activity_type`, or a per-entry detail view are additive if
  native later needs them; the `{"activity": [...]}` contract stays stable for
  `US-E5-NAT-1`.
- `ActivityLog` is append-only and covered by the existing erasure flow — no
  separate retention/deletion logic was added.
