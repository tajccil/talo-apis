# US-E8-API-1 · Term date extraction and confirm flow

> **Epic:** [E8 — School Term Dates via Chat](E8-00-epic-school-term-dates-via-chat.md) · Priority **P1** · Due **2026-08-15**  
> **Milestone:** Phase 2 — W6 Push + Voice + Terms · GitLab [#34](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/34)  
> **Branch:** `feature/E8-school-term-dates-via-chat`  
> **Status:** ⬜ Todo

#### User story
**AS A** parent
**I WANT** term dates extracted from uploads and saved to child profile
**SO THAT** brief can remind me

#### Acceptance criteria
- Given upload when extracted then confirm prompt in chat
- Given user confirms then family_members.term_dates saved
- Given multiple children when ambiguous then chat asks which child
- Given one child when auto-assign
- Given extraction result when shown then parent can edit dates before save
- Given unconfirmed extraction when user navigates away then dates not persisted
- Given Gemini extraction call times out or fails (30s timeout per NFR performance targets) then the response tells the user extraction failed and offers manual entry, without a stack trace or raw error leaking to the client
- Given the extracted text does not resolve to any usable date range then the response returns an empty `candidates` list rather than guessing, so the confirm UI can fall back to manual entry
- Given a confirm request targets a `family_member_id` that does not belong to the requesting user then the request is rejected (user-scoped queries per Security Requirements) — no cross-household writes
- Given term dates are confirmed then this is treated as children's personal data (CAT 12) — no extra retention beyond the `family_members` document itself, subject to the existing erasure flow (`US-E2-API-3`)

#### Context
Feature 11 (School Term Dates) — priority **P1 for the extraction flow** per the Feature Specifications table (P2 is reserved for the brief-reminder follow-on story, `US-E8-API-2`). This story is the accuracy-sensitive core of Epic E8: a parent uploads a school PDF/photo in chat, Gemini extracts candidate term dates, and — per the Risks & Mitigations table ("Term-date extraction accuracy: Medium/Medium — mitigated by mandatory confirm step + manual edit") — nothing is saved until the parent explicitly confirms (and can edit) the result. It feeds `US-E8-API-2` (brief `termReminders` + `term_date` suggestion rule) and is consumed in the UI by `US-E8-NAT-1` (talo-native chat confirm card).

#### Current codebase state
All of this is net-new — nothing under `backend/app/automation/term_date_extractor.py` or an `/api/term-dates` blueprint exists yet.

Two hard blocking dependencies, both still open per the codebase map:
- **`US-E0-API-2`** (`POST /api/chat/attachments`) does not exist yet. This story needs *some* uploaded file to extract from. If `US-E0-API-2` isn't merged first, do not fabricate a file upload path — build the extraction service (`term_date_extractor.py`) and its unit tests against raw bytes/mime-type input (so it's independently testable), and have the `/api/term-dates/extract` route accept an `attachment_id` looked up via whatever `US-E0-API-2` exposes, with a `# TODO(US-E0-API-2)` if the attachment storage lookup isn't available yet — don't stub in fake extracted dates.
- **`US-E2-API-1`** (`family_members` MongoEngine model) does not exist yet. This story adds a `term_dates` field to that model. If `US-E2-API-1` isn't merged first, do not invent a parallel family-member collection — coordinate sequencing, or land the field addition as a follow-up commit once the base model exists.

Reusable pattern already in this codebase: `backend/app/automation/llm_extractor.py` is the existing Gemini REST client (`_ENDPOINT`, `_post_json()`, `is_enabled(config)` gated on `GEMINI_API_KEY`, `requests.post(..., timeout=...)`, JSON-only response parsing that returns `None` on any failure so callers can fall back gracefully). **Reuse this shape** for `term_date_extractor.py` rather than adding a new Gemini SDK/client — the only material difference is that term-date extraction sends an **image/PDF part** (`{"inlineData": {"mimeType": ..., "data": <base64>}}`) alongside the text prompt instead of text-only content, since Gemini's `generateContent` endpoint is multimodal.

#### Scope
- In scope: `term_date_extractor.py` (Gemini multimodal extraction call), `POST /api/term-dates/extract` (returns candidates, does not persist), `POST /api/term-dates/confirm` (persists to `family_members.term_dates`), the `term_dates` field addition to the `family_members` model, ambiguous-child detection/auto-assign logic.
- Out of scope: the attachment upload endpoint itself (`US-E0-API-2`), the `family_members` model's base CRUD (`US-E2-API-1`), brief/suggestion surfacing (`US-E8-API-2`), the native confirm UI (`US-E8-NAT-1`).
- No new "pending extraction" collection: the extraction result is handed back to the client and the client sends it back (verbatim or edited) on confirm — this is what makes "unconfirmed extraction not persisted" trivially true, since the server never writes anything until `/confirm` is called.

#### Technical approach
- New file `backend/app/automation/term_date_extractor.py`:
  - `extract_term_dates(config, file_bytes: bytes, mime_type: str) -> dict | None` — builds a Gemini `generateContent` request with a system prompt instructing it to return `{"candidates": [{"label": "Autumn Term", "start_date": "YYYY-MM-DD", "end_date": "YYYY-MM-DD"}, ...]}`, using the same `_ENDPOINT`, `is_enabled(config)`, and `timeout=config.get("LLM_TIMEOUT_SECONDS") or 30` (30s per NFR "Gemini calls: 30s timeout") pattern as `llm_extractor.py`. Returns `None` on any failure (network error, non-200, unparseable JSON) — never raises.
- New file `backend/app/api/term_dates.py`:
  ```python
  term_dates_bp = Blueprint("term_dates", __name__, url_prefix="/api/term-dates")

  @term_dates_bp.post("/extract")
  @login_required
  def extract():
      # body: {"attachment_id": "<id from POST /api/chat/attachments>"}
      # 1. load attachment bytes/mime via US-E0-API-2's storage
      # 2. call term_date_extractor.extract_term_dates(...)
      # 3. load g.current_user's family_members (via US-E2-API-1)
      # 4. shape response below
      ...

  @term_dates_bp.post("/confirm")
  @login_required
  def confirm():
      # body: {"family_member_id": "...", "term_dates": [{"label":..., "start_date":..., "end_date":...}]}
      # validates family_member_id belongs to g.current_user, appends/replaces term_dates, saves, returns updated member
      ...
  ```
  Register `term_dates_bp` in `app/__init__.py::_register_blueprints`.
- Register `term_dates_bp` in `app/__init__.py::_register_blueprints`, following the same pattern as `brief_bp`/`connections_bp`.
- `POST /api/term-dates/extract` response contract:
  ```json
  {
    "candidates": [{"label": "Autumn Term", "start_date": "2026-09-01", "end_date": "2026-10-23"}],
    "children": [{"id": "...", "name": "Jamie"}],
    "ambiguous_child": true,
    "auto_assigned_family_member_id": null
  }
  ```
  When the user has exactly one child, `ambiguous_child: false` and `auto_assigned_family_member_id` is set. When extraction produces zero usable candidates, `candidates: []` (client falls back to manual entry — see AC above). No `extraction_id`/server-side state is created; the client resubmits the (possibly edited) `candidates` verbatim on confirm.
- `POST /api/term-dates/confirm` request/response contract:
  ```json
  // request
  {"family_member_id": "abc123", "term_dates": [{"label": "Autumn Term", "start_date": "2026-09-01", "end_date": "2026-10-23"}]}
  // response 200
  {"family_member_id": "abc123", "term_dates": [{"label": "Autumn Term", "start_date": "2026-09-01", "end_date": "2026-10-23"}]}
  // response 403/404 when family_member_id isn't the caller's
  {"error": "not_found", "message": "...", "request_id": "..."}
  ```
- Data model: extend the `family_members` document (from `US-E2-API-1`) with `term_dates` — a `ListField(EmbeddedDocumentField(TermDate))` where `TermDate` has `label`, `start_date`, `end_date`, `source` (default `"chat_upload"`), `confirmed_at`. Add this in the same `models/family_members.py` file `US-E2-API-1` creates, not a separate model.
- Errors: structured JSON per CAT 15 (`{"error", "message", "request_id"}`), same as other blueprints.

#### Test plan
New file `backend/tests/test_term_dates_api.py`, pytest + mongomock, using `conftest.py` fixtures (`app`, `client`, `make_user`, `auth_headers`) plus a `make_family_member` helper (add one if `US-E2-API-1` hasn't already added a fixture) and `monkeypatch` to stub `term_date_extractor.extract_term_dates` (never call the real Gemini API in tests, per project convention):
- `test_extract_requires_auth` — no `Authorization` header → 401.
- `test_extract_returns_candidates_when_gemini_succeeds` — monkeypatch extractor to return candidates, assert response shape.
- `test_extract_returns_empty_candidates_when_gemini_fails_or_times_out` — monkeypatch extractor to return `None`, assert `candidates: []` and no 500.
- `test_extract_auto_assigns_when_one_child` — one `family_members` doc for the user → `ambiguous_child: false`, `auto_assigned_family_member_id` set.
- `test_extract_flags_ambiguous_when_multiple_children` — two+ `family_members` docs → `ambiguous_child: true`.
- `test_confirm_saves_term_dates_to_family_member` — POST confirm, then reload the `family_members` doc and assert `term_dates` persisted.
- `test_confirm_rejects_family_member_belonging_to_another_user` — seed a family member for a different user, confirm returns 404/403, no write occurs.
- `test_confirm_without_prior_extract_call_never_persisted` — asserts there is no server-side extraction state to "leave behind" (nothing written unless `/confirm` is called).

#### Manual verification
```bash
### 1. Extract (attachment_id from a prior /api/chat/attachments upload)
curl -X POST http://localhost:5000/api/term-dates/extract \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"attachment_id": "att_123"}'
### Expect 200, {"candidates": [...], "children": [...], "ambiguous_child": ...}

### 2. Confirm
curl -X POST http://localhost:5000/api/term-dates/confirm \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"family_member_id": "abc123", "term_dates": [{"label": "Autumn Term", "start_date": "2026-09-01", "end_date": "2026-10-23"}]}'
### Expect 200, term_dates persisted on the family member

### 3. Cross-user rejection
curl -X POST http://localhost:5000/api/term-dates/confirm \
  -H "Authorization: Bearer $OTHER_USER_TOKEN" -H "Content-Type: application/json" \
  -d '{"family_member_id": "abc123", "term_dates": []}'
### Expect 404/403, no data changed
```

#### Definition of done
- [ ] All acceptance criteria above pass (automated tests green)
- [ ] `API_DOCUMENTATION.md` updated with `### POST /api/term-dates/extract` and `### POST /api/term-dates/confirm` entries (Auth required: Yes, Request/Response JSON blocks) matching the existing doc convention
- [ ] No P0/P1 bugs open
- [ ] MR targets `stage`, branch `feature/34-term-date-extraction-confirm`
- [ ] Confirmed sequencing with `US-E0-API-2` and `US-E2-API-1` (or landed the documented TODO/stub instead of faking data)

#### Details

| Field | Value |
|-------|-------|
| Epic | E8 — School Term Dates via Chat |
| Repo | talo-apis |
| Week | W6 |
| Deadline | 2026-08-15 |
| Phase 2 features | 11 |
| Dependencies | US-E0-API-2; US-E2-API-1 |
| Deliverables | term_date_extractor.py |

#### Development workflow (CAT 10)
- Branch: `feature/<issue-iid>-<short-slug>` (use GitLab issue IID after creation)
- MR target: `stage` (requires approver review per CortexCraft CI/CD standard)
- Definition of done: all acceptance criteria pass; no P0/P1 bugs

#### Standards applicable
- [ ] CAT 15 (API)
- [ ] CAT 12 (profile/children data)

---
_Assigned by **tajccil** per Phase 2 plan. Source: `talo/epics-and-stories.csv`._

---

## Definition of Done (local workflow)

- [ ] Implementation complete
- [ ] All acceptance criteria above verified
- [ ] Tests written and passing (all test cases green)
- [ ] Committed on branch `feature/E8-school-term-dates-via-chat` and pushed to GitLab
- [ ] Ticket [#34](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/34) status updated

