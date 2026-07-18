# US-E2-API-3 — Account and Profile Erasure

Implementation write-up for `DELETE /api/profile/erasure` (GDPR / CAT 12 hard
erasure) on the talo-apis backend.

## Objective

Allow an authenticated user to **permanently** erase their personal/household
data via `DELETE /api/profile/erasure`. This is a **hard delete**, not a soft
delete, and satisfies the CAT 12 children's-data compliance requirement.

## What was already present vs. what changed

A prior attempt at this endpoint existed but verified erasure by **email
re-confirmation** (`{"confirm_email": "..."}`) and returned a non-spec response
shape. The issue explicitly mandates **password re-confirmation** with fixed
request/response bodies and specific test names, so the route and tests were
rewritten. The reusable pieces already built to spec were kept:

- `app/models/erasure_audit.py` — the non-PII audit model (kept).
- `app/services/erasure_service.py` — deletion + audit + session invalidation
  (kept; extended for graceful optional-model skipping).
- `session_epoch`-based session invalidation in `app/auth/session.py` (reused).

## Files changed

| File | Change |
|---|---|
| `backend/app/api/profile.py` | Rewrote `erase_account` to verify by password and return the spec bodies. Route stays thin. |
| `backend/app/services/erasure_service.py` | Data-driven `(Model, owner-field)` cascade; core models imported directly, `Suggestion`/`ActivityLog` resolved optionally and skipped when absent. |
| `backend/tests/test_erasure_api.py` | Rewritten with the required test names and password-user fixtures. |
| `backend/app/api/docs.py` | Updated the OpenAPI operation spec for the endpoint (password body, 200/403). |
| `API_DOCUMENTATION.md` | Rewrote §24 Account Erasure API with the full contract and design/limitation notes. |
| `document.md` | This write-up. |

No new API module, no new architecture, no plugin framework.

## How each requirement was met

### Authentication
Reuses the existing `@login_required` decorator (`app/auth/session.py`).
Unauthenticated callers get `401` before any body handling.

### Verification — password re-confirmation
Request body `{"password": "..."}`, validated with the existing
`app.auth.password_service.verify_password(user.password_hash, pw)` (Argon2id).
On failure the route returns the exact body `{"error": "Password verification
failed."}` with `403`. Email confirmation was deliberately **not** implemented;
this decision is documented in `API_DOCUMENTATION.md`.

### Hard delete — generic cascade
`erasure_service` iterates a `(Model, owner-field)` list rather than calling each
model explicitly:

```python
_CORE_COLLECTIONS = [(Profile, "user_id"), (FamilyMember, "user_id")]
_OPTIONAL_COLLECTIONS = [
    ("app.models.suggestion", "Suggestion", "user_id"),
    ("app.models.activity_log", "ActivityLog", "user_id"),
]
```

Each collection is counted then `queryset.delete()`-d (true hard delete — no
`deleted_at` stamp). Future user-owned collections join by adding one line.

### Gracefully skips missing models
`Suggestion` (US-E4-API-1) and `ActivityLog` (US-E5-API-1) do not exist yet.
They are resolved via `importlib` at call time and skipped on
`ImportError`/`AttributeError`, so their absence never fails the endpoint.

### Children's data (CAT 12)
`FamilyMember` records (which may carry a child's `date_of_birth`) are
**permanently** deleted, including any previously soft-deleted ones — no
soft-retention.

### Audit record — no PII
Exactly one record is written to the separate `erasure_audits` collection:
`{event, hashed_user_id, deleted_counts, erased_at}`. The user id is stored only
as a **salted SHA-256** (salted with the app secret); name, email, DOB, profile
and phone are never stored.

### Session invalidation — implemented
The app uses stateless JWTs carrying a `sepoch` claim checked against
`User.session_epoch` on every request. Erasure increments `session_epoch`, so
every outstanding token — including the caller's — `401`s on its next request.
This is real invalidation, so the "stateless limitation" fallback does **not**
apply.

### User record untouched
The `User` document is **not** deleted (out of scope per the issue). The only
write to it is the `session_epoch` increment (the invalidation mechanism, not
erasure of identity/PII). Future `User`/connected-account anonymisation is noted
as a follow-up.

### Response
Success: `200` with `{"success": true, "message": "Account data erased
successfully."}`. Errors: `401` (no auth), `403` (bad password), `500`
(project-wide error handler, project response format).

## Tests

`backend/tests/test_erasure_api.py` — run with the repo venv:

```
cd backend && ../venv/bin/python -m pytest tests/test_erasure_api.py -p no:cacheprovider -p no:warnings -v
```

Result: **9 passed, 2 skipped**.

| Test | Result |
|---|---|
| `test_erasure_requires_auth` | pass |
| `test_erasure_password_verification` | pass |
| `test_erasure_rejects_non_string_password` | pass — malformed password hits 403, not 500 |
| `test_erasure_deletes_profile` | pass |
| `test_erasure_deletes_family_members` | pass |
| `test_erasure_deletes_suggestions` | **skipped** — `Suggestion` model not implemented yet (US-E4-API-1) |
| `test_erasure_deletes_activity_log` | **skipped** — `ActivityLog` model not implemented yet (US-E5-API-1) |
| `test_erasure_skips_missing_models` | pass — proves the endpoint succeeds despite those two models being absent |
| `test_erasure_writes_non_personal_audit` | pass |
| `test_erasure_invalidates_sessions` | pass |
| `test_erasure_is_idempotent` | pass |

The two skips are honest (`pytest.importorskip`): they cannot seed data for
models that do not exist, and creating stub models would be scope creep into
US-E4/US-E5. `test_erasure_skips_missing_models` is the real guarantee that
their absence is handled. They will run automatically once those models land.

Full backend suite after the change: **934 passed, 2 skipped**.

## Known limitation

OAuth-only accounts (Google/Microsoft/Apple sign-in) have no `password_hash`,
so `verify_password` fails and they receive `403` — they cannot self-serve
erasure through this password-only pilot endpoint. A follow-up story should add
an email/OAuth verification path for those accounts. Documented in
`API_DOCUMENTATION.md`.

## Manual verification

```
DELETE /api/profile/erasure
Authorization: Bearer <token>
Content-Type: application/json

{ "password": "user_password" }
```

Confirms: profile removed, family members removed (incl. children), suggestions
& activity logs removed once those models exist, one non-PII audit row created,
sessions invalidated (old token 401s), `User` record retained.

## Acceptance checklist

- [x] `DELETE /api/profile/erasure` implemented
- [x] Authentication required (`401` when missing)
- [x] Password verification (`403` `{"error":"Password verification failed."}`)
- [x] Hard delete for Profile, FamilyMember, Suggestion, ActivityLog (generic cascade)
- [x] Gracefully skips missing models
- [x] Children's data permanently erased (no soft-retention)
- [x] Non-personal audit record written (salted hash, no PII)
- [x] Session invalidation implemented (`session_epoch` bump)
- [x] `User` model left untouched (only `session_epoch` incremented)
- [x] Automated tests pass (9 passed, 2 intentional skips)
- [x] `API_DOCUMENTATION.md` updated
