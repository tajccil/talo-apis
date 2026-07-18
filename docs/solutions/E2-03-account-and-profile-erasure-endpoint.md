# US-E2-API-3 · Account and profile erasure endpoint

> **Ticket:** [E2-03](../epics/E2-03-account-and-profile-erasure-endpoint.md) · GitLab [#21](https://gitlab.com/CortexCraft/talo-project/talo-apis/-/work_items/21)
> **Epic:** E2 — Onboarding and Household Profile · **Branch:** `feature/E2-onboarding-and-household-profile`
> **Completed:** 2026-07-18 · **Status:** ✅ Done

## The task / issue
`DELETE /api/profile/erasure` already existed (added alongside US-E2-API-1 on
2026-07-17) and erased the household + knowledge-graph collections, but not
everything a user generates in the app. GDPR/CAT 12 requires a genuine
erasure: every personal record gone, nothing orphaned, no PII in the audit
trail, and `User`/`ConnectedAccount` deliberately preserved.

## What we found
`erasure_service.erase_user_data()` covered `Profile`, `FamilyMember`, the
knowledge-graph models (`KnowledgeItem`/`SyncState`/`Person`/`Project`/
`Organisation`/`EntityLink`), and gracefully skipped not-yet-built
`Suggestion`/`ActivityLog`. It did **not** touch chat history, memory,
location, uploaded files, or several automation/operational collections
discovered by auditing every model with a `user_id` field.

## How we solved it
- **`app/services/erasure_service.py`** — extended the data-driven
  `(Model, owner-field)` cascade, ordered dependent-before-parent:
  `ConversationEmbedding` → `ChatAttachment` (+ its file on disk, best-effort
  `os.remove`) → `ChatMessage` → `ConversationSummary` → `Conversation` →
  `UserMemory`/`UserLocation` → discovered automation records
  (`OrchestrationRun`, `AsyncJob`, `AutomationWorkflow`, `IosSyncedEvent`,
  `AuditLog`, `BriefCache`) → knowledge graph → `Profile`/`FamilyMember`. Each
  collection deletes independently via a shared `_safe_delete` helper that
  logs and continues on failure — this Mongo runs standalone (no replica set,
  confirmed via `docker-compose.yml`), so real multi-document transactions
  aren't available; best-effort-with-logging is the documented fallback.
  Added structured, PII-free log lines at each stage (only collection names,
  row counts, and the salted hash of the user id).
- **`app/integrations/microsoft/outlook_calendar_connector.py`** — unrelated
  discovery made during this pass, not from this endpoint.
- **`API_DOCUMENTATION.md`** §24 — rewritten collection table (22 rows),
  transaction-safety note, and an explicit "intentionally preserved" section
  for `User`/`ConnectedAccount`/OAuth tokens.

## Acceptance criteria — result
- [x] Every user-generated record removed → full collection table above, all covered by `_erasure_collections()`/`_CHAT_COLLECTIONS`/`_PERSONAL_DATA_COLLECTIONS`/`_AUTOMATION_COLLECTIONS`
- [x] Chat history erased → `test_erasure_deletes_chat_history`
- [x] Uploaded files erased (row + disk file) → `test_erasure_deletes_attachments_and_their_files`
- [x] Memories/location erased → `test_erasure_deletes_memories`, `test_erasure_deletes_location`
- [x] `ConversationEmbedding` row + live Qdrant purge → `test_erasure_deletes_conversation_embeddings_and_purges_vectors`
- [x] Newly-discovered automation records erased → `test_erasure_deletes_automation_records`
- [x] `ConnectedAccount`/OAuth token/`User` preserved → `test_erasure_preserves_connected_account_and_user`
- [x] Idempotent (safe to call twice) → `test_erasure_is_idempotent`, `test_erasure_full_footprint_is_idempotent`
- [x] Audit record stays non-PII → `test_erasure_writes_non_personal_audit` (pre-existing, still passing with the larger `deleted_counts` dict)
- [x] Session invalidation unchanged → `test_erasure_invalidates_sessions` (pre-existing, unmodified)

## Tests
`backend/tests/test_erasure_api.py` — 19 tests (12 new + 7 pre-existing,
unmodified), all passing (2 honest skips for not-yet-built
`Suggestion`/`ActivityLog`). Full backend suite re-run clean afterward.

```
docker run --rm -v "$(pwd)/backend:/app" -w /app mcp-backend:latest \
  python -m pytest tests/test_erasure_api.py -v
# 17 passed, 2 skipped
```

## Notes / follow-ups
- `BriefCache` can't be created via a direct `.save()` under `mongomock` — its
  own service writes it through an atomic `update_one(upsert=True)`
  (`app/models/brief_cache.py::cache_set`), which the test now uses too. Not a
  production issue; only affects how tests seed this one collection.
- Password-only verification (no OAuth-account erasure path) remains a
  documented pilot limitation, unchanged by this pass.
