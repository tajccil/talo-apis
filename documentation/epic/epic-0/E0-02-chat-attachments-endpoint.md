# US-E0-API-2 · Chat attachments endpoint for term-date uploads

> **Epic:** [E0 — Chat Assistant Core](README.md) · **Priority** P1 · **Status** ✅ Done (2026-07-07)
> **Ticket spec:** [`../../../docs/epics/E0-02-chat-attachments-endpoint-for-term-date-uploads.md`](../../../docs/epics/E0-02-chat-attachments-endpoint-for-term-date-uploads.md)
> **Solution log:** [`../../../docs/solutions/E0-02-chat-attachments-endpoint.md`](../../../docs/solutions/E0-02-chat-attachments-endpoint.md)
> **Auth / base URL / how to run:** see [epic README](README.md#how-to-connect-this-api-shared-by-all-tickets)

---

## 1. What we built

A parent can now **upload a PDF or photo of school term dates inside chat**. This ticket is the **upload + storage half only**: the file is validated, stored, and a `ChatAttachment` row is recorded with `status: "queued"`. The actual date extraction (a Gemini call) is a **later** ticket — `US-E8-API-1` — and is deliberately *not* built here; a `# TODO(US-E8-API-1)` marks the hook.

New blueprint `chat_bp` at prefix **`/api/chat`**. The primary endpoint:

| Method & path | Auth | What it does |
|---------------|------|--------------|
| `POST /api/chat/attachments` | ✅ | Upload a PDF/JPEG/PNG (`multipart/form-data`) → store + queue → return `attachment_id`. |
| `GET /api/chat/attachments/<id>` | ✅ | Fetch one attachment's metadata (owner only). |
| `GET /api/chat/attachments/<id>/file` | ✅ | Stream the stored file back inline (owner only) — used as the `<img>` src for thumbnails. |
| `DELETE /api/chat/attachments/<id>` | ✅ | Delete an attachment's DB row **and** its stored file (owner only). |

**Bonus — conversation history** (same blueprint, added alongside E0 so the chat UI can persist ChatGPT-style threads). Each row is scoped to the current user, and reads nest each message's attachments under the message:

| Method & path | What it does |
|---------------|--------------|
| `POST /api/chat/conversations` | Start a new conversation (optional `title`). |
| `GET /api/chat/conversations` | List the user's conversations (paginated, newest first). |
| `GET /api/chat/conversations/<id>` | Full conversation: messages in order + nested attachments. |
| `GET /api/chat/conversations/<id>/attachments` | A conversation's uploads (incl. ones not linked to a message), newest-first — used to restore file chips after a reload/restart. |
| `GET /api/chat/conversations/<id>/messages` | Paginated messages for a conversation. |
| `POST /api/chat/conversations/<id>/messages` | Append a message; link uploaded attachments via `attachment_ids`. |
| `DELETE /api/chat/conversations/<id>` | Delete a conversation with its messages + attachment files. |

**Storage & limits**

- Files are saved to local disk under `CHAT_UPLOAD_DIR` (gitignored `uploads/…` for the pilot) with a random `uuid4` filename.
- Max size: **`CHAT_ATTACHMENT_MAX_BYTES` = 10 MB** (also enforced globally via `MAX_CONTENT_LENGTH`).
- Allowed types (allowlist): `application/pdf`, `image/jpeg`, `image/png`.

---

## 2. How to pass the parameters

### `POST /api/chat/attachments` — **`multipart/form-data`** (not JSON)

| Field | In | Type | Required | Notes |
|-------|----|------|----------|-------|
| `file` | form-data | file | ✅ | The upload. Its MIME type must be `application/pdf`, `image/jpeg`, or `image/png`. Missing → `400 no_file`; wrong type → `400 unsupported_file_type`; over 10 MB → `413 file_too_large`. |
| `conversation_id` | form-data | string | — | Optionally pre-link the upload to a conversation you own. Unknown/foreign id → `404 not_found`. |

### `POST /api/chat/conversations` — JSON

| Field | Type | Required | Notes |
|-------|------|----------|-------|
| `title` | string | — | Optional. Truncated to 200 chars. If omitted, it's auto-set from the first user message. |

### `POST /api/chat/conversations/<id>/messages` — JSON

| Field | Type | Required | Notes |
|-------|------|----------|-------|
| `role` | string | ✅ | `"user"` or `"assistant"`. Anything else → `400 bad_request`. |
| `text` | string | — | The rendered message text. |
| `kind` | string | — | Optional client-side classifier (e.g. a message subtype). |
| `tool` | string | — | Optional: the tool this assistant message came from. |
| `result` | object | — | Optional structured result payload. Must be an object if present. |
| `attachment_ids` | string[] | — | Attachment ids to link to this message. Ids you don't own, or already bound to another message, are silently skipped. |

### Query params (list endpoints)

| Endpoint | Param | Default | Max |
|----------|-------|---------|-----|
| `GET /conversations` | `limit` | 50 | 100 |
| `GET /conversations` | `offset` | 0 | 100000 |
| `GET /conversations/<id>/messages` | `limit` | 200 | 500 |
| `GET /conversations/<id>/messages` | `offset` | 0 | 1000000 |

---

## 3. How to send requests

Set `$TOKEN` first (see [epic README](README.md#getting-a-token)).

### Upload an attachment (the core of this ticket)

```bash
curl -s -X POST http://localhost:5000/api/chat/attachments \
  -H "Authorization: Bearer $TOKEN" \
  -F "file=@term_dates.pdf;type=application/pdf"
```

Pre-link it to a conversation:

```bash
curl -s -X POST http://localhost:5000/api/chat/attachments \
  -H "Authorization: Bearer $TOKEN" \
  -F "file=@term_dates.pdf;type=application/pdf" \
  -F "conversation_id=665f1c…"
```

> ⚠️ Don't set `Content-Type: application/json` here — `-F` makes curl send `multipart/form-data` with the right boundary automatically.

### Poll an attachment's status / download it

```bash
curl -s -H "Authorization: Bearer $TOKEN" \
  http://localhost:5000/api/chat/attachments/<attachment_id>

curl -s -H "Authorization: Bearer $TOKEN" \
  http://localhost:5000/api/chat/attachments/<attachment_id>/file -o downloaded.pdf
```

### Full conversation flow (create → upload → post message → read back)

```bash
# 1) create a conversation
CID=$(curl -s -X POST http://localhost:5000/api/chat/conversations \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"title":"School term dates"}' | jq -r .conversation_id)

# 2) upload a file linked to it
AID=$(curl -s -X POST http://localhost:5000/api/chat/attachments \
  -H "Authorization: Bearer $TOKEN" \
  -F "file=@term_dates.pdf;type=application/pdf" -F "conversation_id=$CID" | jq -r .attachment_id)

# 3) append a user message that references the attachment
curl -s -X POST http://localhost:5000/api/chat/conversations/$CID/messages \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d "{\"role\":\"user\",\"text\":\"Here are our term dates\",\"attachment_ids\":[\"$AID\"]}"

# 4) read the whole thread back
curl -s -H "Authorization: Bearer $TOKEN" http://localhost:5000/api/chat/conversations/$CID
```

### JavaScript upload (browser, cookie session)

```js
const form = new FormData();
form.append("file", fileInput.files[0]);         // a File from an <input type=file>
// form.append("conversation_id", convoId);      // optional

const res = await fetch("http://localhost:5000/api/chat/attachments", {
  method: "POST",
  credentials: "include",                          // send session cookie
  body: form,                                      // do NOT set Content-Type manually
});
const { attachment_id, status } = await res.json();
```

---

## 4. How to see the response (output)

### `POST /api/chat/attachments` — success (`200`)

```json
{
  "attachment_id": "665f1e2a9c3b4d0012ab34cd",
  "conversation_id": null,
  "message_id": null,
  "filename": "term_dates.pdf",
  "content_type": "application/pdf",
  "size_bytes": 48213,
  "status": "queued",
  "created_at": "2026-07-07T10:15:30.123456+00:00"
}
```

- `attachment_id` — the handle the chat client polls/references later.
- `status` — always `"queued"` on upload. It advances to `processing`/`done`/`failed` only once Epic E8's extractor exists.
- `conversation_id`/`message_id` — `null` until linked via a message POST (or set now if you passed `conversation_id`).

### `GET /api/chat/conversations/<id>` — full thread

```json
{
  "conversation": { "conversation_id": "…", "title": "School term dates", "message_count": 1, "updated_at": "…" },
  "messages": [
    {
      "id": "…", "role": "user", "text": "Here are our term dates", "kind": null, "tool": null, "result": null,
      "attachments": [ { "attachment_id": "…", "filename": "term_dates.pdf", "content_type": "application/pdf", "status": "queued", "…": "…" } ]
    }
  ]
}
```

### Error responses

| Situation | HTTP | Body |
|-----------|------|------|
| No / invalid token | 401 | `{"error":"unauthorized","message":"Sign in required."}` |
| No `file` field | 400 | `{"error":"no_file","message":"Attach a file under the 'file' field (multipart/form-data)."}` |
| Wrong type (e.g. `.exe`) | 400 | `{"error":"unsupported_file_type","message":"Only PDF, JPEG, and PNG files are accepted."}` |
| Over the 10 MB limit | 413 | `{"error":"file_too_large","message":"File exceeds the 10MB limit."}` |
| `conversation_id` not yours / unknown | 404 | `{"error":"not_found","message":"Conversation not found."}` |
| `role` not user/assistant (message POST) | 400 | `{"error":"bad_request","message":"'role' must be 'user' or 'assistant'."}` |

On a rejected upload (`400`/`413`) **no file is written and no DB row is created** — the size check runs before the file is saved.

---

## 5. How to connect this API

1. **Base URL:** `http://localhost:5000` (dev) — see [epic README → run](README.md#how-to-run-the-backend).
2. **Authenticate:** cookie or Bearer JWT on every call — see [epic README → How to connect](README.md#how-to-connect-this-api-shared-by-all-tickets).
3. **Upload path:** POST `multipart/form-data` with a `file` field. Let the HTTP client set the `Content-Type` boundary; never hard-code `application/json` for this route.
4. **Recommended client wiring:**
   - Create/choose a conversation → `POST /conversations`.
   - Upload the file → `POST /attachments` (optionally with `conversation_id`) → keep the returned `attachment_id`.
   - Persist the chat message → `POST /conversations/<id>/messages` with `attachment_ids: [attachment_id]`, which binds the file to that message.
   - Render the thread later → `GET /conversations/<id>` (attachments arrive nested under their message).
   - Show/preview the file → `GET /attachments/<id>/file`.
5. **Status polling:** treat `status: "queued"` as "received, not yet processed". Extraction (Epic E8, `US-E8-API-1`) will move it to `done`/`failed` later; build your UI to poll `GET /attachments/<id>` for that transition.

### Acceptance criteria — verified

- ✅ Image/PDF upload → stored + `status:"queued"` row created (`test_attachment_upload_accepts_pdf`, `..._accepts_image`).
- ✅ Unsupported type → `400`, no row created (`test_attachment_upload_rejects_bad_type`).
- ✅ Over size limit → `413`, no row created (`test_attachment_upload_rejects_oversized_file`).
- ✅ Response includes an `attachment_id` the client can poll/reference (asserted in the accept-pdf test).
- ✅ No auth → `401` (`test_attachment_upload_requires_auth`).

Full suite: **90 passed** (`cd backend && venv/bin/python -m pytest -p no:warnings`).

---

## 7. Frontend wiring — attachment icon in the Automation composer (2026-07-13)

The reference frontend previously had **no** attachment control on the Automation
page (`/automation`); the composer was only a textarea + mic + send. The paperclip
button is now wired so a file can be uploaded from that chat and referenced by the
automation flow. Files: `frontend/src/pages/AutomationChat.tsx`,
`frontend/src/api/client.ts` (new `api.upload` FormData helper), `frontend/src/styles.css`.

**How it connects (3 calls, all cookie-authed via the same-origin `/api` proxy):**

1. **Lazily create a conversation** the first time a file is attached — attachments
   are conversation-scoped, so they need one to hang off:
   ```
   POST /api/chat/conversations   {"title":"Automation"}
   → 201 {"conversation_id": "...", ...}
   ```
2. **Upload the file** (`multipart/form-data`, no JSON) with that `conversation_id`:
   ```
   POST /api/chat/attachments
   form fields: file=<blob>, conversation_id=<id>
   → 200 {"attachment_id","filename","content_type","status":"queued", ...}
   ```
   The UI shows each upload as a removable chip; unsupported types surface the
   backend's `400 unsupported_file_type` message, oversize surfaces `413`.
3. **Every automation message now passes `conversation_id`** so the collect flow can
   resolve "the file / photo I uploaded":
   ```
   POST /api/automation/collect   {"message": "...", "conversation_id": "<id>", "state": ...}
   → {..., "referenced_attachment": {"attachment_id","filename","content_type"}}
   ```

**Content questions are answered by reading the file (Gemini vision).** The composer
sends the ids of files attached to a message as `attachment_ids` on
`/api/automation/collect`. When a file is attached **and** the message asks about its
contents ("tell me about this", "what is it saying", "what's in the image", "read
this", "who is in this photo"), the flow reads the actual file with Gemini's
multimodal model (`app/automation/vision.py`) and returns the answer as
`reply: "attachment_answer"`. Images and PDFs are both supported (sent inline,
base64). If the model is unavailable or errors, it falls back to an honest
`reply: "attachment_unreadable"` note — the turn never dead-ends. A real command that
merely carries a file ("add an event tomorrow at 4pm") is unaffected and still routes
normally. (Before this, an attached image + "what it saying" was routed to **mail
search** and returned emails.)

Verified live: an uploaded invoice image + "tell me about this" returned its invoice
number, amount and due date. Needs the same `GEMINI_API_KEY` / `LLM_ASSIST_ENABLED`
as the rest of the assist; timeout `LLM_VISION_TIMEOUT_SECONDS` (default 45s).

> **Note:** this is the *reference* frontend; the production frontend (separate repo)
> should wire the paperclip the same way using the three calls above. The
> backend/API half is unchanged from §1–§5.

---

## 8. Persistence & visibility — uploads survive a container restart (2026-07-13)

**Where files live.** Uploads are written to a dedicated folder,
`CHAT_UPLOAD_DIR = /app/uploads/chat_attachments` (config default). In dev that is
**bind-mounted to the host** at `./backend/uploads/chat_attachments` (see
`docker-compose.yml`), and the `ChatAttachment` metadata row lives in Mongo, which
persists via the named `mongodata` volume. So **both the file and its DB row survive
`docker compose restart` / `up` (without `-v`)** — verified live: upload → restart
`backend` → the file still lists and streams `200 image/png`.

**Making them visible again.** The Automation page is otherwise stateless, so two
additions let a user see previously uploaded files after a reload or restart:

1. The composer stores its conversation id in `localStorage` (`automation_conversation_id`).
2. On load it calls **`GET /api/chat/conversations/<id>/attachments`** and re-renders
   each upload as a chip. Image chips show a real **thumbnail** via
   `GET /api/chat/attachments/<id>/file` (same-origin, so the session cookie
   authenticates the `<img>`); PDFs show a 📄 icon.

**Removing.** The chip's × calls **`DELETE /api/chat/attachments/<id>`**, which
deletes the row *and* unlinks the file from disk — so a removed upload does not
reappear on the next restore. "New chat" only forgets the conversation id (starts a
fresh one); the previous files stay stored on the server.

**New endpoints tested** (`backend/tests/test_chat_api.py`): list returns unlinked
uploads newest-first, is owner-scoped (`404` for others) and auth-gated (`401`);
delete removes row + file, is owner-only (`404`, untouched), and `404`s on a missing id.
Full backend suite: **472 passed** (1 known env-specific crypto-tamper failure).
