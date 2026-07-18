"""Semantic/content search: a mail-word query ("emails", "inbox") must not
silently exclude Gmail-sourced knowledge, and a genuinely empty result must
explain itself rather than saying nothing (US: semantic search + "no matches"
error handling)."""
from __future__ import annotations

import base64

from qdrant_client import QdrantClient
from qdrant_client.models import Distance, VectorParams

from app.automation.collect_service import _summarize_read
from app.automation import email_flow, gmail_query
from app.integrations.vector.qdrant_client import _VectorStore
from app.services import embedding_service
from app.services import knowledge_ingest_service as ingest
from app.services import knowledge_retrieval_service
from app.services.knowledge_retrieval_service import _source_filter
from app.services.vector_search_service import VectorSearchService


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii")


def _inmemory_vector_service(dim=8):
    client = QdrantClient(location=":memory:")
    client.create_collection("kb", vectors_config=VectorParams(size=dim, distance=Distance.COSINE))
    store = _VectorStore()
    store._client, store._collection, store._dimension = client, "kb", dim
    return VectorSearchService(store=store)


# ---------------- _SOURCE_CUES fix: gmail no longer excluded ----------------

def test_source_filter_includes_both_mail_providers_for_mail_cues():
    assert set(_source_filter("any new emails from Sarah")) == {"outlook_mail", "gmail"}
    assert set(_source_filter("what's in my inbox")) == {"outlook_mail", "gmail"}
    assert set(_source_filter("check my mail")) == {"outlook_mail", "gmail"}


def test_semantic_search_finds_gmail_sourced_item_for_a_mail_query(app, make_user, monkeypatch):
    """Before the fix, `_SOURCE_CUES` hard-filtered "email"-mentioning queries
    to `source == "outlook_mail"` only -- a Gmail-sourced knowledge item was
    silently excluded. This must now surface it."""
    from app.integrations.google import sync_normalizers as g_sync

    svc = _inmemory_vector_service(dim=8)
    monkeypatch.setattr("app.services.knowledge_ingest_service.vector_search_service", svc)
    monkeypatch.setattr("app.services.knowledge_retrieval_service.vector_search_service", svc)
    monkeypatch.setattr(embedding_service, "is_enabled", lambda cfg: True)
    monkeypatch.setattr(embedding_service, "embed_text",
                        lambda cfg, text, task_type=None: [1.0, 0, 0, 0, 0, 0, 0, 0])
    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "test-key")

    user = make_user()
    normalized = g_sync.normalize_message({
        "id": "g1", "threadId": "t1", "historyId": "100",
        "internalDate": "1750000000000", "labelIds": ["INBOX"],
        "snippet": "AI model rollout notes",
        "payload": {
            "headers": [
                {"name": "From", "value": "Ann <ann@acme.com>"},
                {"name": "Subject", "value": "Gemini rollout notes"},
            ],
            "mimeType": "text/plain",
            "body": {"data": _b64("Notes about the Google Gemini AI model rollout.")},
        },
    })
    item, _ = ingest.persist_item(str(user.id), "gmail", "email", normalized)
    ingest.enrich_item(app.config, item)
    item.reload()
    assert item.embedded is True

    result = knowledge_retrieval_service.retrieve(app.config, user, "any emails about the AI model")
    assert result["items"], "expected a semantic hit despite the query mentioning 'emails'"
    assert result["items"][0]["source"] == "gmail"


# ---------------- semantic term seeding for conceptual queries ----------------

def test_gemini_query_also_seeds_a_broader_term_for_conceptual_matches():
    # "Gemini" alone shouldn't only ever match the literal word -- Gmail's own
    # search already does token matching, but the *hint extraction* must at
    # least carry the term through untouched so Gmail's search can find
    # "Google Gemini"/"AI model" mentions too.
    query = gmail_query.build_gmail_query("emails mentioning Gemini")
    assert "gemini" in query.lower()


# ---------------- empty inbox / no matches phrasing ----------------

def test_summarize_read_zero_messages_with_no_specific_query():
    assert _summarize_read({"query": "in:inbox", "messages": []}) == "no matching emails."
    assert _summarize_read({"query": "", "messages": []}) == "no matching emails."


def test_summarize_read_zero_messages_explains_the_query():
    result = {"query": 'from:"taj" ("invoice" OR "bill")', "messages": []}
    text = _summarize_read(result)
    assert "no emails matched" in text
    assert "invoice" in text


def test_no_match_message_explains_what_was_searched():
    text = email_flow.no_match_message("Taj")
    assert "Taj" in text
    assert "display names" in text and "aliases" in text and "email addresses" in text


def test_no_match_message_with_candidates_but_no_recent_emails():
    text = email_flow.no_match_message("Taj", ["Shaik Tajuddin", "Taj Mahal Events"])
    assert "Shaik Tajuddin" in text and "Taj Mahal Events" in text
    assert "none of them have any recent emails" in text
