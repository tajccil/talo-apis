"""Phase 3 — cross-application knowledge graph + entity resolution.

Covers the load-bearing behaviours: email as the strong cross-app join key,
ambiguous names never auto-merging, idempotent re-linking, Contacts seeding a
canonical Person, person-centric queries, non-destructive merge, and GDPR
erasure of the new collections.
"""
from __future__ import annotations

from app.integrations.microsoft import sync_normalizers
from app.models.entity_link import EntityLink
from app.models.person import STATUS_MERGED, Person
from app.services import (
    entity_linking_service as linking,
    entity_query_service as query,
    entity_resolution_service as resolver,
    knowledge_ingest_service as ingest,
    personal_context_service,
)


def _persist_email(user, mid, sender_email, to_email="me@x.com", subject="Hi", preview="body"):
    normalized = sync_normalizers.normalize_message({
        "id": mid, "subject": subject,
        "from": {"emailAddress": {"name": "Sarah", "address": sender_email}},
        "toRecipients": [{"emailAddress": {"address": to_email}}],
        "bodyPreview": preview, "receivedDateTime": "2026-07-16T10:00:00Z",
    })
    item, _ = ingest.persist_item(str(user.id), "outlook_mail", "email", normalized)
    return item


# ---------- resolution ----------

def test_email_is_the_strong_cross_app_join(app, make_user):
    user = make_user()
    # An email from sarah, then a calendar event she attends — same email.
    email_item = _persist_email(user, "m1", "sarah@x.com")
    linking.link_knowledge_item(email_item)

    ev = sync_normalizers.normalize_event({
        "id": "e1", "subject": "Sync", "start": {"dateTime": "2026-07-17T09:00:00"},
        "end": {"dateTime": "2026-07-17T09:30:00"},
        "attendees": [{"emailAddress": {"name": "Sarah", "address": "SARAH@x.com"}}],
    })
    ev_item, _ = ingest.persist_item(str(user.id), "outlook_calendar", "event", ev)
    linking.link_knowledge_item(ev_item)

    people = Person.objects(user_id=str(user.id), emails="sarah@x.com")
    assert people.count() == 1  # one canonical Person across both apps
    person = people.first()
    items = query.person_knowledge(user, str(person.id), limit=10)
    assert {i.item_type for i in items} == {"email", "event"}


def test_ambiguous_name_never_auto_merges(app, make_user):
    user = make_user()
    p1, _ = resolver.resolve_person(user, name="John Smith", email="john1@x.com", origin="email")
    p2, _ = resolver.resolve_person(user, name="John Smith", email="john2@y.com", origin="email")
    assert str(p1.id) != str(p2.id)
    # A bare "John Smith" mention with no email must NOT merge onto either — it
    # creates a provisional low-confidence Person instead.
    p3, conf = resolver.resolve_person(user, name="John Smith", origin="mention")
    assert str(p3.id) not in {str(p1.id), str(p2.id)}
    assert conf < 0.6
    assert Person.objects(user_id=str(user.id)).count() == 3


def test_name_fuzzy_match_resolves_to_existing(app, make_user):
    user = make_user()
    p1, _ = resolver.resolve_person(user, name="Jonathan Appleseed", email="j@x.com", origin="email")
    # A close spelling with no email resolves to the existing person (single winner).
    p2, conf = resolver.resolve_person(user, name="Jonathan Appleseeed", origin="mention")
    assert str(p2.id) == str(p1.id)


# ---------- linking ----------

def test_linking_is_idempotent(app, make_user):
    user = make_user()
    item = _persist_email(user, "m1", "sarah@x.com")
    linking.link_knowledge_item(item)
    first = EntityLink.objects(user_id=str(user.id)).count()
    linking.link_knowledge_item(item)  # re-sync
    assert EntityLink.objects(user_id=str(user.id)).count() == first  # no duplicate edges


def test_contact_seeds_person_and_later_email_resolves_to_it(app, make_user):
    user = make_user()
    contact = sync_normalizers.normalize_contact({
        "id": "c1", "displayName": "Sarah Lee", "emailAddresses": [{"address": "sarah@x.com"}],
        "companyName": "Acme",
    })
    c_item, _ = ingest.persist_item(str(user.id), "outlook_contacts", "contact", contact)
    linking.link_knowledge_item(c_item)

    seeded = Person.objects(user_id=str(user.id), emails="sarah@x.com").first()
    assert seeded is not None
    assert seeded.source_contact_id == "c1"
    assert seeded.origin == "contact"

    # A later email from the same address resolves to the seeded contact Person.
    person, conf = resolver.resolve_person(user, name="S", email="sarah@x.com", origin="email")
    assert str(person.id) == str(seeded.id)
    assert conf == 1.0


def test_unlink_removes_edges(app, make_user):
    user = make_user()
    item = _persist_email(user, "m1", "sarah@x.com")
    linking.link_knowledge_item(item)
    assert EntityLink.objects(user_id=str(user.id), source_id=str(item.id)).count() > 0
    # remove_item cascades to unlink.
    ingest.remove_item(str(user.id), "outlook_mail", "m1")
    assert EntityLink.objects(user_id=str(user.id), source_id=str(item.id)).count() == 0


# ---------- merge ----------

def test_merge_persons_repoints_edges(app, make_user):
    user = make_user()
    item = _persist_email(user, "m1", "sarah@x.com")
    linking.link_knowledge_item(item)
    survivor, _ = resolver.resolve_person(user, name="Sarah", email="sarah@x.com")
    other, _ = resolver.resolve_person(user, name="Sarah Lee", email="sarah.lee@y.com", origin="email")
    # give `other` an edge
    linking._upsert_edge(str(user.id), str(item.id), "person", str(other.id), "mentioned", None, 0.5, "Sarah Lee")

    resolver.merge_persons(user, survivor, other)
    other.reload()
    assert other.status == STATUS_MERGED
    assert other.merged_into == str(survivor.id)
    assert EntityLink.objects(user_id=str(user.id), entity_id=str(other.id)).count() == 0
    assert "sarah.lee@y.com" in survivor.emails


# ---------- context engine ----------

def test_personal_context_snapshot_shape(app, make_user):
    user = make_user()
    item = _persist_email(user, "m1", "sarah@x.com")
    linking.link_knowledge_item(item)
    snap = personal_context_service.personal_context_snapshot(user)
    assert set(snap) >= {"people", "active_projects", "recurring_meetings", "routines", "preferences", "locations"}
    assert any(p["emails"] == ["sarah@x.com"] for p in snap["people"])


# ---------- GDPR ----------

def test_erasure_removes_graph_collections(app, make_user):
    from app.services import erasure_service
    user = make_user()
    item = _persist_email(user, "m1", "sarah@x.com")
    linking.link_knowledge_item(item)
    assert Person.objects(user_id=str(user.id)).count() >= 1

    counts = erasure_service.erase_user_data(user)["deleted_counts"]
    assert counts["persons"] >= 1
    assert counts["entity_links"] >= 1
    assert Person.objects(user_id=str(user.id)).count() == 0
    assert EntityLink.objects(user_id=str(user.id)).count() == 0
