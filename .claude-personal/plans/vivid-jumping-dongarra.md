# Plan: ChatGPT-like chat context + attachments (analysis & phased redesign)

## Context

Goal: make the chat behave like ChatGPT — each message carries only its *own*
attachments; old files/history are not blindly resent; context is retrieved
semantically (top-k, relevance-gated); the model never hallucinates missing
params. The request lists 17 areas. **A large share is already implemented** —
this plan separates *what exists (reuse)* from *what to build*, then phases the
build for minimal, backward-compatible impact.

> Evidence base: three read-only audits (attachment flow, retrieval/memory,
> params/weather/swagger/security). Key file:line refs are inline below.

---

## 1. Current architecture — what ALREADY exists (reuse, don't rebuild)

- **Attachment upload/storage/security:** `POST /api/chat/attachments` validates a
  pdf/jpeg/png MIME allowlist, 10 MB cap, UUID stored names (no path traversal),
  never exposes `file_path` (`api/chat.py`, `models/chat_attachment.py`). Rows link
  `conversation_id`/`message_id`.
- **Per-message linkage:** the composer already uploads then sends `attachment_ids`
  with the message; a turn *with* ids answers about *those* files (`collect_service._collect_impl`).
- **Semantic retrieval infra:** Qdrant wrapper + user-scoped filter
  (`vector_search_service.py`), Gemini `gemini-embedding-001` 768-d with query/doc
  asymmetry (`embedding_service.py`), prompt assembly + token budget + recency-decay
  ranking (`prompt_builder.py`, `context_manager.py`).
- **Rolling summary:** regenerated every 8 msgs post-turn (`conversation_summary_service.py`,
  `post_turn_service.py`); injected for the current convo.
- **Long-term memory:** stable user facts extracted + injected top-20
  (`memory_extractor.py`, `memory_service.py`, `prompt_builder._memory_block`).
- **Missing-param asking (no hallucination):** `intent_schemas.py`
  `Requirement`/`is_complete`/`questions_for` already force asks for recipient email,
  calendar date/time, meeting attendees; deletes are `mode="write"` → approval gate
  (`execution_policy.py`). **Requirements 6 & 7 are essentially already met.**
- **Location reuse:** `collect_service._resolve_here` + `location_service.is_fresh`
  (15-min) — reuse a fresh fix, else ask; never guess (**requirement 8 met**).
- **Weather is server-side only** (`weather_connector.py`; the browser/LLM never
  call Google directly) — **requirement 13's architecture is already correct.**
- **Swagger:** `/api/docs`, `/api/swagger`, `/api/openapi.json`, `/api/developer/routes`
  exist, gated by `ENABLE_API_DOCS` (`api/docs.py`, `config.py`).
- **Async worker queue** (Celery+Redis, `app/tasks/`) — built this session; the
  natural place to run attachment extraction off the request path.

## 2. Problems identified (the real gaps)

- **P1 — old images auto-resent (requirement 1).** On a tool-less turn the code
  auto-attaches the last **4 images** to Gemini with no relevance/keyword gate
  (`collect_service.py` image-memory-window seeding ~789-793 and ~902-908;
  `conversation_context.recent_image_attachments`, `_IMAGE_MEMORY_WINDOW`). PDFs
  re-enter only via a keyword path; text turns send nothing. **This auto image
  window is the concrete "resends attachments" bug.**
- **P2 — attachments aren't semantically searchable.** No text extraction (upload
  leaves `status="queued"` forever — `chat.py:138` TODO), no chunk/embed, no
  `extracted_text`/`summary`/`vector_id` fields. Cross-turn access is keyword-only,
  not semantic (requirements 2,4,10).
- **P3 — retrieval embeds only whole-conversation summaries** (one vector/convo),
  and is wired only into the smalltalk fallback — not per-message, not attachments,
  no min-score floor (requirements 2,3,5,12).
- **P4 — content re-read from disk every call**, never cached (requirement 16).
- **P5 — flat storage** `uploads/chat_attachments/<uuid>.ext` (requirement 9 wants
  conversation/message nesting).
- **P6 — Swagger on by default** (`ENABLE_API_DOCS=True`), unauthenticated; no
  prod/dev env concept (requirement 14).
- **P7 — MIME trust:** allowlist checks the client-declared header only (no
  magic-byte sniff), no explicit executable rejection (requirement 15).
- **P8 — Weather 403:** config, not code — the **Weather API isn't enabled** on the
  Cloud project (or `GOOGLE_MAPS_API_KEY` is API-restricted to exclude it); Places
  succeeds while `currentConditions` 403s → Weather-API-specific.

## 3. Proposed architecture

Conversation → Message → Attachment(s), where **each turn sends only its own
message's attachments**, and everything else comes from **relevance-gated
retrieval** over an indexed store:

```
Upload ──► store (nested) ──► [worker] extract → chunk → embed → Qdrant + cache text/summary on row
Turn   ──► current message + current-message attachments (Priority 1-2)
       └─► retrieve top-k (≥ score floor): past messages, past attachment chunks
            → inject past attachments as SUGGESTIONS (name+summary), full text only
              if clearly needed (Priority 3-4)
       └─► rolling summary (Priority 5)
       ──► build prompt in that priority order ──► LLM
```

## 4. Database changes (`models/chat_attachment.py`)

Add (all additive/nullable — backward compatible): `extracted_text` (StringField),
`summary` (StringField), `vector_ids` (ListField), `extraction_error` (StringField),
`page_count`/`ocr` metadata optional. Reuse existing `status` (queued→processing→
done→failed). New Qdrant payload for attachment chunks: `{user_id, conversation_id,
attachment_id, chunk_index, kind:"attachment"}`, keyed `uuid5(attachment_id:chunk)`.
(Optionally a per-message embedding later; not required for the attachment goal.)

## 5. Attachment lifecycle (target)

Upload → validate (+magic-byte sniff) → store at `uploads/<conversation_id>/<attachment_id>/<uuid>.ext`
→ row `status=queued` → **enqueue extraction on the Celery worker** → extract
(PDF: `pypdf`; DOCX: `python-docx` — new MIME; image: reuse **Gemini vision**
caption/OCR, no new OCR dep) → chunk → embed (reuse `embedding_service`) → upsert
Qdrant → cache `extracted_text`+`summary` on the row → `status=done`. **Never
reprocess** when `status=done` and `extracted_text` present.

## 6. Prompt-building flow (requirement 5/12 priority order)

System → conversation summary → retrieved relevant messages → retrieved relevant
attachments (as suggestions; content only if needed) → **current-message
attachments** → current user message. Implemented by extending
`context_manager.build_context` (already assembles summary/memory/retrieved) — add
an attachment-retrieval source + the "suggestion vs full-content" gate, and broaden
its wiring beyond the smalltalk path.

## 7. Retrieval flow

Query embed → Qdrant search (user-scoped filter, `kind` in {message?,attachment},
top-k, **new min cosine floor**) → drop below floor → rank by recency-decay
(`prompt_builder.rank`) → for attachments, include summary always, full chunk text
only when score is high / question clearly references a document.

## 8. Weather verification findings + new internal endpoint

Backend calls `weather.googleapis.com/.../currentConditions:lookup` server-side with
`GOOGLE_MAPS_API_KEY` (`weather_connector.py`); the 403 bubbles as
`UpstreamServiceError(...403...blocked)`. **Root cause = Cloud config:** enable the
**Weather API** in the project AND ensure the key's API-restrictions include it
(Places already works → key is valid). Fix in Google Cloud Console — no code.

**IN SCOPE now (per decision):** add a thin internal `GET /api/weather` REST
endpoint (new small blueprint or on an existing one, `@login_required`,
`?location=<city|lat,lng>` and optional `?forecast=1`) that calls the existing
`WeatherConnector` server-side and returns its JSON. Keeps the "backend calls the
provider; frontend/LLM never call Google directly" rule for non-chat clients, and
degrades with the connector's existing `UpstreamServiceError`/`MapsNotConfigured`
handling (so it returns the same clean 502/503 as today until the Cloud fix lands).
Reuses `WeatherConnector`; no provider logic duplicated.

## 9. Swagger environment strategy (requirement 14)

Introduce `APP_ENV` (`development`|`production`, default `production`) in `config.py`.
Default `ENABLE_API_DOCS = _bool("ENABLE_API_DOCS", APP_ENV == "development")` →
**docs OFF in prod unless explicitly enabled**, mirroring `ENABLE_DEV_LOGIN_PAGE`.
The registration guard in `__init__.py` already conditionally mounts `docs_bp`, so
flipping the default removes `/api/docs|swagger|openapi.json|developer/routes` in
prod. Dev/local/Docker set `APP_ENV=development`.

## 10. Step-by-step implementation plan

### COMMITTED NOW (this iteration) — quick wins, low risk, backward-compatible
- **Phase 1 — Attachment scoping (the actual #1 fix).** Each turn sends only its own
  `attachment_ids`; **remove the auto image-memory window** (`recent_image_attachments`
  seeding in `collect_service.py` ~789-793 & ~902-908); keep the explicit
  "the PDF I uploaded" reference but relevance-gate it (only when the message clearly
  refers to a document). Tests: an old image is NOT resent on an unrelated later turn;
  a current-message image IS still answered; explicit reference still works.
- **Phase 2 — Swagger prod-off + MIME hardening.** Add `APP_ENV`
  (default `production`); `ENABLE_API_DOCS` defaults to on only in development, so
  `/api/docs|swagger|openapi.json|developer/routes` disappear in prod. Add magic-byte
  content sniffing + explicit executable rejection to the upload path.
- **Weather — new `GET /api/weather` endpoint** (§8) reusing `WeatherConnector`;
  document the 403 as a Cloud Console fix.
- **Confirm requirements 6,7,8** (missing-param asking, param reuse, fresh-location
  reuse) already hold — cover with focused tests; no rebuild.

### DEFERRED (follow-up, after the above lands)
- **Phase 3 — Attachment ingestion pipeline** (new fields + nested storage +
  PDF/DOCX/image extract→chunk→embed on the Celery worker + cache; idempotent; add
  DOCX to the allowlist).
- **Phase 4 — Attachment semantic retrieval + prompt-priority rewiring** (index
  chunks in Qdrant; min-score floor; suggestion-vs-full-content gate; broaden
  retrieval beyond the smalltalk path).

## Verification

- Backend `pytest` stays green (currently 904); add: attachment-scoping tests
  (no auto-resend), extraction idempotency, retrieval score-floor, swagger-off when
  `APP_ENV=production`, MIME-sniff rejection.
- Live: upload a PDF in convo A, ask a matching question later (retrieved), ask an
  unrelated question (not retrieved); confirm `/api/docs` 404s under
  `APP_ENV=production`.
- `frontend tsc` clean; existing chat/attachment endpoints unchanged (backward compat).

## Not solved here / flags
- Weather 403 is a Cloud Console fix (no code).
- This branch (`19-us-e2-api-1-...`) already mixes other teams' WIP — all changes
  above are additive/backward-compatible; I will not touch unrelated WIP.
