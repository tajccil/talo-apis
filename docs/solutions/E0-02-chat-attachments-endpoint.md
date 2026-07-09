# US-E0-API-2 · Chat attachments endpoint for term-date uploads

> **Ticket:** [E0-02](../epics/E0-02-chat-attachments-endpoint-for-term-date-uploads.md) · GitLab [#12](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/12)
> **Epic:** E0 — Chat Assistant Core · **Branch:** `feature/E0-chat-assistant-core`
> **Completed:** 2026-07-07 · **Status:** ✅ Done

## The task / issue
Let a parent upload a **PDF or photo of school term dates** inside chat, so TALO
can later extract the dates. This ticket is the **upload/storage half only**:
store the file and record it as `queued`. The actual date extraction (a Gemini
call) is a later ticket, **US-E8-API-1** — must not be built here.

## What we found
- No `/api/chat/attachments` route existed; **no file-upload handling existed
  anywhere** — every route was JSON-only.
- No storage config/pattern existed, so per the ticket we use local-disk storage
  for the pilot (gitignored `uploads/`).
- Clear house patterns to follow: blueprint + `@login_required` + `g.current_user`
  (`app/api/maps.py`), MongoEngine model with `meta`/`to_public_dict()`/`utcnow`
  (`app/models/audit_log.py`), and JSON error shape `{"error","message"}` with the
  global error handlers in `app/__init__.py`.

## How we solved it
- **`app/models/chat_attachment.py`** — new `ChatAttachment` document:
  `user_id`, `filename`, `file_path`, `content_type`, `size_bytes`,
  `status` (`queued|processing|done|failed`, default `queued`), `created_at`.
  `to_public_dict()` exposes `attachment_id`. Registered in `app/models/__init__.py`.
- **`app/api/chat.py`** — new `chat_bp` (`/api/chat`), `POST /attachments`,
  `@login_required`:
  1. require a `file` field (else `400 no_file`);
  2. validate mimetype against the PDF/JPEG/PNG allowlist (else `400 unsupported_file_type`);
  3. measure size from the stream and reject over the limit (`413 file_too_large`)
     — checked *before* writing, so nothing is stored;
  4. save to `CHAT_UPLOAD_DIR` under a random `uuid4` name, create the
     `ChatAttachment` row as `queued`, return it.
  A `# TODO(US-E8-API-1)` marks where extraction will later be triggered — no
  queue/worker built prematurely.
- **`app/config.py`** — `CHAT_UPLOAD_DIR`, `CHAT_ATTACHMENT_MAX_BYTES` (10 MB),
  and `MAX_CONTENT_LENGTH` (global hard cap / DoS guard).
- **`app/__init__.py`** — registered `chat_bp`.
- **`.gitignore`** — ignore `uploads/` (local-disk storage isn't committed).

## Acceptance criteria — result
- [x] **Image/PDF upload → stored + extraction job queued** —
  `test_attachment_upload_accepts_pdf` / `..._accepts_image` (row created,
  `status="queued"`, file written to the upload dir).
- [x] **Unsupported type → 400, no job queued** — `test_attachment_upload_rejects_bad_type`
  (`.exe` → `400 unsupported_file_type`, `ChatAttachment.objects().count() == 0`).
- [x] **Over size limit → 413, no job queued** — `test_attachment_upload_rejects_oversized_file`.
- [x] **Response includes an `attachment_id`** — asserted in the accept-pdf test;
  documented for the chat client to poll/reference.

## Tests
All green — full backend suite:

```
$ venv/bin/python -m pytest -p no:warnings   (in backend/)
90 passed in 2.34s      # 85 prior + 5 new (tests/test_chat_api.py)
```

## Notes / follow-ups
- **Response code is `200`** to match the ticket's stated contract (test plan +
  manual verification). `201 Created` would be marginally more RESTful; kept `200`
  so the frontend/native client integrates against the documented shape.
- **Extraction is deliberately not implemented** — `status` stays `queued`; the
  `# TODO(US-E8-API-1)` hook is where E8 will read the stored file.
- **Storage is local disk** for the pilot (`uploads/`, gitignored). Moving to
  object storage later only touches `chat.py`'s save step + `file_path`.
- `API_DOCUMENTATION.md` §12 "Chat APIs" documents the endpoint (auth, request,
  response, errors, frontend usage).
- **GitLab ticket status** not flipped automatically — token is `read_api` (read-only).
