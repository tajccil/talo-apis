"""A single piece of knowledge synced from a connected app (an email, calendar
event, contact, task, or note) — the unified record behind the assistant's
long-term, cross-application memory.

Unlike the rest of this codebase, which deliberately never persists connected-app
content (see ``base_connector._AUDIT_SKIP_KEYS``), a ``KnowledgeItem`` stores
BOTH the normalized raw content (``raw``) and the LLM-extracted metadata
(``summary``/``topics``/``action_items``/...). This is what lets the assistant
answer "what did Sarah ask me yesterday?" from memory instead of re-fetching
live. The raw body is capped (``KNOWLEDGE_MAX_BODY_CHARS``) and the whole record
is user-scoped + wired into GDPR erasure.

Dedup/idempotency is keyed on ``(user_id, source, source_id)`` where
``source_id`` is the provider's stable id (Microsoft Graph ImmutableId). A
re-sync that sees an unchanged ``content_hash`` is a cheap no-op; a changed one
updates in place and resets ``enriched``/``embedded`` so Phase-2 enrichment
re-runs. The embedding vector itself lives ONLY in Qdrant (like
``ConversationEmbedding``); ``embedding_point_id`` is the pointer back.
"""
from __future__ import annotations

from mongoengine import (
    BooleanField,
    DateTimeField,
    DictField,
    Document,
    FloatField,
    ListField,
    StringField,
)

from app.models.types import utcnow

# item_type values (the kind of connected-app record this knowledge came from).
ITEM_EMAIL = "email"
ITEM_EVENT = "event"
ITEM_CONTACT = "contact"
ITEM_TASK = "task"
ITEM_NOTE = "note"


class KnowledgeItem(Document):
    meta = {
        "collection": "knowledge_items",
        "indexes": [
            {"fields": ["user_id", "source", "source_id"], "unique": True},
            {"fields": ["user_id", "item_type", "-item_timestamp"]},
            {"fields": ["user_id", "enriched"]},
            "content_hash",
        ],
    }

    # --- identity / dedup ---
    user_id = StringField(required=True)
    source = StringField(required=True)  # connector service_key, e.g. "outlook_mail"
    item_type = StringField(required=True)  # email|event|contact|task|note
    source_id = StringField(required=True)  # provider stable id (Graph ImmutableId)
    etag = StringField()  # provider change token (@odata.etag / changeKey)
    content_hash = StringField()  # sha256 of normalized raw — skip re-extract/re-embed when unchanged

    # --- raw (normalized provider content; the load-bearing field for entity
    # resolution — keeps STRUCTURED participants {name,email}, not just strings) ---
    raw = DictField()

    # --- extracted metadata (Phase 2; may be empty when the LLM is unavailable) ---
    title = StringField()
    summary = StringField()
    topics = ListField(StringField())
    action_items = ListField(DictField())
    deadlines = ListField(DictField())
    people = ListField(StringField())  # WEAK string mentions only (structured lives in `raw`)
    orgs = ListField(StringField())
    projects = ListField(StringField())
    dates = ListField(StringField())
    priority = StringField()  # low|normal|high
    importance = FloatField(default=0.0, min_value=0.0, max_value=1.0)
    sentiment = StringField()
    follow_up = StringField()

    # --- pipeline bookkeeping ---
    item_timestamp = DateTimeField()  # the source's own time (received/created/due)
    extractor_version = StringField()
    enriched = BooleanField(default=False)  # Phase-2 extraction done
    embedded = BooleanField(default=False)
    embedding_point_id = StringField()  # Qdrant point id
    is_deleted = BooleanField(default=False)  # provider @removed soft-delete
    created_at = DateTimeField(default=utcnow)
    updated_at = DateTimeField(default=utcnow)

    def to_public_dict(self) -> dict:
        return {
            "id": str(self.id),
            "source": self.source,
            "item_type": self.item_type,
            "title": self.title,
            "summary": self.summary,
            "topics": list(self.topics or []),
            "people": list(self.people or []),
            "projects": list(self.projects or []),
            "priority": self.priority,
            "importance": self.importance,
            "item_timestamp": self.item_timestamp.isoformat() if self.item_timestamp else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
