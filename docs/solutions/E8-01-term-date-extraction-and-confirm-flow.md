# US-E8-API-1 · Term date extraction and confirm flow

> **Ticket:** [E8-01](../epics/E8-01-term-date-extraction-and-confirm-flow.md) · GitLab [#34](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/34)
> **Epic:** E8 — School Term Dates via Chat · **Branch:** `feature/E8-school-term-dates-via-chat`
> **Completed:** 2026-07-20 · **Status:** ✅ Done

A parent uploads a school PDF/photo in chat; Gemini extracts candidate term/holiday
dates; the parent **confirms (and may edit)** them; only then are they saved onto
the child's `family_members` document. The confirm-before-save rule is a hard
requirement (Risks & Mitigations: "term-date extraction accuracy — mitigated by a
mandatory confirm step + manual edit"), so it is enforced **structurally**:
`/extract` reads and returns candidates but persists nothing, and `/confirm` is the
only writer.

- **Scope:** backend only (API-1) — extractor, `/api/term-dates/extract` + `/confirm`,
  the `term_dates` field, ambiguous-child/auto-assign logic.
- **Out of scope (API-2, not touched here):** brief `termReminders`, the `term_date`
  suggestion rule.
- **Zero-regression by design:** four additive existing-file edits (all pre-approved),
  everything else new files; no existing endpoint, schema, or business logic changed.

## The task

Implement US-E8-API-1's acceptance criteria: upload → extract → confirm-prompt →
save to `family_members.term_dates`; auto-assign the one child or ask which when
several; allow editing before save; never persist an unconfirmed extraction;
degrade gracefully on Gemini timeout/failure (no stack trace) and on unusable
output (empty candidates); reject a `family_member_id` that isn't the caller's
(404, no cross-household write); treat term dates as CAT 12 children's data covered
by the existing erasure flow.

## What we found

Both dependencies the story listed as "blocking" were already merged on the base
branch (`feature/33`, E7-API-2):
- **`US-E0-API-2`** — chat attachment upload/storage exists (`ChatAttachment`,
  `POST /api/chat/attachments`, owner-scoped lookup, bytes on disk at `file_path`).
- **`US-E2-API-1`** — `FamilyMember` model exists (`user_id`-scoped, soft-deleted).

Reusable patterns adopted rather than reinvented:
- `attachment_qa.py` — the inline multimodal Gemini request shape (`inline_data`
  base64 part; supported types PDF/JPEG/PNG). Its docstring already notes it
  "generalises what US-E8-API-1 needs".
- `llm_extractor._post_json` / `knowledge_extractor` — structured-JSON, circuit
  breaker, **never-raise / return-None** contract.
- `voice.py` / `billing.py` — the CAT-15 `_request_id`/`_ok`/`_err`/`_json_body`
  helpers.
- `family_member_service.py` — thin-route + service split, ISO-date parsing,
  owner-scoped `list_members`/`get_member`.
- `erasure_service.py` — `(FamilyMember, "user_id")` already hard-deletes the whole
  document, so embedded `term_dates` are erased automatically (no change needed).

## How we solved it

**New files**
- `app/automation/term_date_extractor.py` — `extract_term_dates(config, file_bytes,
  mime_type) -> dict | None`. Combines the `attachment_qa` inline part with
  `_post_json`'s `responseMimeType: application/json`, own
  `CircuitBreaker("gemini-term-dates")`, 30s-floor timeout (NFR), `is_enabled` gate.
  Returns `None` on every failure (disabled, unsupported mime, empty bytes, network,
  non-200, timeout, unparseable / non-dict output) — never raises, never half-parses.
- `app/services/term_date_service.py` — resolves the owner-scoped attachment, reads
  bytes, calls the extractor, **normalises candidates leniently** (drops anything it
  can't fully resolve — never guesses), computes children + ambiguity; and, for
  confirm, **validates strictly** and persists via a single `replace_term_dates`
  (REPLACE semantics → idempotent). The only writer.
- `app/api/term_dates.py` — `term_dates_bp` (`/api/term-dates`), `@login_required`
  `POST /extract` + `POST /confirm`, CAT-15 responses, ownership → 404, full envelope
  validation. Ownership is checked **before** body validation so a cross-user id can
  never leak via a validation message.
- Tests: `tests/test_term_date_extractor.py` (12), `tests/test_term_dates_api.py` (29).

**Existing files (all additive, backwards-compatible, pre-approved)**
- `app/models/family_member.py` — new `TermDate` embedded document (`label`,
  `start_date`, `end_date`, `source="chat_upload"`, `confirmed_at`) + `term_dates =
  EmbeddedDocumentListField(TermDate)`. `FamilyMember.to_public_dict()` **unchanged**
  (the existing `GET /api/family-members` schema is byte-identical).
- `app/__init__.py` — import + register `term_dates_bp` (one line each).
- `app/api/docs.py` — additive only (43 insertions, 0 deletions): a `term_dates` tag
  description and two `_OVERLAY` request-body entries, so the OpenAPI regression tests
  (`test_every_tag_used_has_a_description`, `test_every_post_and_patch_route_declares_a_body_or_is_deliberate`)
  cover the two new routes. No existing entry touched.
- `API_DOCUMENTATION.md` — new "School Term Dates" section appended (no existing
  section renumbered or edited).

## Acceptance criteria — result

- [x] Upload → extracted → confirm prompt → `family_members.term_dates` saved on
  confirm → `test_confirm_saves_term_dates_to_family_member`
- [x] Multiple children → ambiguous → ask which → `test_extract_flags_ambiguous_when_multiple_children`
- [x] One child → auto-assign → `test_extract_auto_assigns_when_one_child`
- [x] Parent can edit before save (client resubmits the edited set) →
  `test_confirm_replaces_previous_set`
- [x] Unconfirmed extraction not persisted → `test_extract_persists_nothing`
- [x] Gemini timeout/failure → graceful empty candidates, no stack trace →
  `test_extract_empty_candidates_when_gemini_fails`, extractor unit tests
- [x] Unusable output → empty `candidates` (never guesses) →
  `test_extract_drops_malformed_candidates_never_guesses`
- [x] Confirm for another user's member → rejected, no write →
  `test_confirm_rejects_member_of_another_user_and_writes_nothing`
- [x] CAT 12 — embedded on `family_members`, covered by existing erasure (no extra
  retention; `test_erasure_api.py` unchanged and green)

## Tests

41 new tests (12 extractor unit + 29 API/integration). Full backend suite:
**1658 passed, 1 skipped**. OpenAPI, family-members, erasure, chat, attachment,
suggestion, and brief suites all green (no regressions).

```
pytest tests/test_term_date_extractor.py tests/test_term_dates_api.py -q   # 41 passed
pytest -p no:cacheprovider -p no:warnings                                  # 1658 passed, 1 skipped
```

## Notes / follow-ups

- `/confirm` uses **REPLACE** (the confirmed set becomes the member's full set),
  which is idempotent and matches the response contract. A future "merge multiple
  uploads" behaviour, if wanted, is an additive change.
- `term_dates` is intentionally **not** on `GET /api/family-members` (schema
  preserved); it is surfaced via `/confirm` now and the daily brief in **US-E8-API-2**.
- The `term_date` suggestion rule stub stays inert until **US-E8-API-2** wires it to
  this new field.
