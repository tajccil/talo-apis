# US-E0-API-2 · Chat attachments endpoint for term-date uploads

> **Epic:** [E0 — Chat Assistant Core](E0-00-epic-chat-assistant-core.md) · Priority **P1** · Due **2026-08-15**  
> **Milestone:** Phase 2 — W6 Push + Voice + Terms · GitLab [#12](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/12)  
> **Branch:** `feature/E0-chat-assistant-core`  
> **Status:** ✅ Done (2026-07-07) · see [solution](../solutions/E0-02-chat-attachments-endpoint.md)

#### User story
AS A parent
I WANT to upload PDF or photo of school term dates in chat
SO THAT TALO can extract dates

#### Acceptance criteria
- [ ] Given image or PDF upload when posted to /api/chat/attachments then file stored and extraction job queued
- [ ] Given an unsupported file type (not PDF/JPEG/PNG) then 400 with a clear error, no job queued
- [ ] Given a file over the size limit then 413, no job queued
- [ ] Given upload succeeds then response includes an `attachment_id` the chat client can poll/reference

#### Context
Prerequisite for Epic E8 (School Term Dates via Chat) — `US-E8-API-1` extraction flow reads whatever this endpoint stores. This is purely the upload/storage half; extraction (Gemini call) happens in E8, not here.

#### Current codebase state
- No `/api/chat/attachments` route exists yet. No file-upload handling exists anywhere in the codebase today (all existing routes are JSON-only).
- No blocking dependency on other stories, but this blocks `US-E8-API-1` and the native `US-E0-NAT-2` (document/image picker) which posts to this endpoint.

#### Scope
- In scope: `POST /api/chat/attachments` accepting `multipart/form-data`, validates type (PDF/JPEG/PNG) and size (suggest a cap, e.g. 10MB — confirm with team if a different limit is required), stores the file (local disk or object storage — check `Config` for any existing storage config pattern before introducing a new one; if none exists, local disk under a gitignored `uploads/` dir is sufficient for the pilot), returns `{"attachment_id": "...", "status": "queued"}`.
- Out of scope: actual term-date extraction logic (Gemini call) — that's `US-E8-API-1`. Do not implement extraction here, just queue/store.

#### Technical approach
- New blueprint `backend/app/api/chat.py` → `chat_bp = Blueprint("chat", __name__, url_prefix="/api/chat")`, `POST /attachments`, `@login_required`.
- New model `backend/app/models/chat_attachment.py::ChatAttachment` (MongoEngine `Document`, follow existing `meta`/`to_public_dict()` pattern): `user_id`, `file_path` or `storage_key`, `content_type`, `status` (`queued|processing|done|failed`), `created_at`.
- Validate `request.files["file"]` content-type against an allowlist; reject with structured JSON error (CAT 15: `{"error":"unsupported_file_type","message":"...","request_id":"..."}`).
- "Queued" for this story just means the DB row is created with `status="queued"` — no actual background worker needs to exist yet unless E8 requires one; leave a `# TODO(US-E8-API-1): trigger extraction` comment rather than building a queue/worker prematurely.

#### Test plan
- `backend/tests/test_chat_api.py::test_attachment_upload_requires_auth` — no auth → 401.
- `backend/tests/test_chat_api.py::test_attachment_upload_accepts_pdf` — valid PDF → 200, `attachment_id` returned, `ChatAttachment` row created with `status="queued"`.
- `backend/tests/test_chat_api.py::test_attachment_upload_rejects_bad_type` — `.exe` upload → 400, no row created.
- `backend/tests/test_chat_api.py::test_attachment_upload_rejects_oversized_file` — file > limit → 413.

#### Manual verification
```bash
curl -H "Authorization: Bearer $TOKEN" -F "file=@term_dates.pdf" http://localhost:5000/api/chat/attachments
### Expect: 200 {"attachment_id": "...", "status": "queued"}
```

#### Definition of done
- [ ] All acceptance criteria pass (automated tests green)
- [ ] `API_DOCUMENTATION.md` entry added for `POST /api/chat/attachments` (Auth required: Yes, Request, Response blocks)
- [ ] No P0/P1 bugs open

#### Dependencies
- Depends on: US-E0-API-1 (extended automation routing, same epic, no hard blocker)
- Blocks: US-E8-API-1 (term date extraction), US-E0-NAT-2 (native document/image picker)

#### Details
| Field | Value |
|-------|-------|
| Epic | E0 — Chat Assistant Core |
| Repo | talo-apis |
| Week | W6 |
| Deadline | 2026-08-15 |
| Phase 2 features | — |
| Dependencies | US-E0-API-1 |
| Deliverables | POST /api/chat/attachments |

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

- [x] Implementation complete (`POST /api/chat/attachments` + `ChatAttachment` model)
- [x] All acceptance criteria above verified (mapped to tests in the solution doc)
- [x] Tests written and passing — 90 passed, 0 failed (added 5 tests)
- [x] Committed on branch `feature/E0-chat-assistant-core` (`ac4ffcc`) — push pending your OK
- [ ] Ticket [#12](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/12) status updated _(needs `api`-scope token; current token is read-only)_

