"""Tests for the account/profile erasure endpoint (US-E2-API-3, CAT 12).

Verification is by password re-confirmation (``{"password": "..."}``), so the
fixtures below create a user *with* a password set (the shared ``make_user``
fixture makes OAuth-only users). Two collections named by the acceptance
criteria — ``Suggestion`` (US-E4-API-1) and ``ActivityLog`` (US-E5-API-1) — are
now implemented and erased; their tests still guard the import defensively via
``importorskip`` (a no-op now the models exist), and
``test_erasure_skips_missing_models`` remains the proof that a *genuinely* absent
optional collection never breaks the endpoint.
"""
from __future__ import annotations

import os
import types

import pytest

from app.auth.password_service import hash_password
from app.auth.session import issue_session_token
from app.integrations.core import crypto
from app.models.async_job import AsyncJob
from app.models.audit_log import AuditLog
from app.models.automation_workflow import AutomationWorkflow
from app.models.brief_cache import CACHE_WEATHER, BriefCache, cache_set
from app.models.chat_attachment import ChatAttachment
from app.models.chat_message import ROLE_USER, ChatMessage
from app.models.connected_account import ConnectedAccount
from app.models.conversation import Conversation
from app.models.conversation_embedding import ConversationEmbedding
from app.models.conversation_summary import ConversationSummary
from app.models.erasure_audit import ErasureAudit
from app.models.family_member import FamilyMember
from app.models.ios_synced_event import IosSyncedEvent
from app.models.orchestration_run import OrchestrationRun
from app.models.profile import Profile
from app.models.user import User
from app.models.user_location import UserLocation
from app.models.user_memory import UserMemory

PASSWORD = "correct-horse-battery"


@pytest.fixture()
def user(make_user):
    """A user with a password set (erasure requires password re-confirmation)."""
    u = make_user(email="parent@example.com")
    u.password_hash = hash_password(PASSWORD)
    u.save()
    return u


def _seed_household(client, headers):
    """Seed a profile plus two children (one active, one soft-deleted)."""
    client.put("/api/profile", json={"display_name": "Lucy", "postcode": "EH1 1AA"}, headers=headers)
    client.post("/api/family-members",
                json={"name": "Sam", "relationship": "child", "date_of_birth": "2018-05-01"},
                headers=headers)
    drop = client.post("/api/family-members", json={"name": "Alex"}, headers=headers).get_json()["id"]
    client.delete(f"/api/family-members/{drop}", headers=headers)


def _erase(client, headers, password=PASSWORD):
    return client.delete("/api/profile/erasure", json={"password": password}, headers=headers)


def test_erasure_requires_auth(client):
    """No credentials -> 401, before any body/password handling."""
    r = client.delete("/api/profile/erasure", json={"password": PASSWORD})
    assert r.status_code == 401


def test_erasure_password_verification(client, user, auth_headers):
    """A wrong password -> 403 with the exact documented body; nothing deleted."""
    headers = auth_headers(user)
    _seed_household(client, headers)

    r = _erase(client, headers, password="wrong-password")
    assert r.status_code == 403
    assert r.get_json() == {"error": "Password verification failed."}
    # No data removed on a failed verification.
    assert Profile.objects(user_id=str(user.id)).count() == 1
    assert FamilyMember.objects(user_id=str(user.id)).count() == 2  # incl. soft-deleted


def test_erasure_rejects_non_string_password(client, user, auth_headers):
    """A malformed (non-string) password lands in the 403 path, not a 500."""
    headers = auth_headers(user)
    _seed_household(client, headers)

    r = client.delete("/api/profile/erasure", json={"password": 123}, headers=headers)
    assert r.status_code == 403
    assert r.get_json() == {"error": "Password verification failed."}
    assert Profile.objects(user_id=str(user.id)).count() == 1


def test_erasure_oauth_only_requires_matching_email(client, make_user, auth_headers):
    """OAuth-only account (no password): a wrong/missing confirm_email -> 403,
    nothing deleted. Right-to-erasure must not be blocked for OAuth users, but the
    typed-email re-confirmation still guards the irreversible delete."""
    oauth_user = make_user(email="oauth@example.com")  # make_user sets no password
    assert oauth_user.password_hash is None
    headers = auth_headers(oauth_user)
    _seed_household(client, headers)

    # Missing confirmation.
    r = client.delete("/api/profile/erasure", json={}, headers=headers)
    assert r.status_code == 403
    assert r.get_json() == {"error": "Email confirmation failed."}
    # Wrong email.
    r = client.delete(
        "/api/profile/erasure", json={"confirm_email": "someone-else@example.com"}, headers=headers
    )
    assert r.status_code == 403
    assert Profile.objects(user_id=str(oauth_user.id)).count() == 1
    assert FamilyMember.objects(user_id=str(oauth_user.id)).count() == 2


def test_erasure_oauth_only_succeeds_with_matching_email(client, make_user, auth_headers):
    """OAuth-only account erases when confirm_email matches (case-insensitively)."""
    oauth_user = make_user(email="Oauth@Example.com")
    headers = auth_headers(oauth_user)
    _seed_household(client, headers)

    r = client.delete(
        "/api/profile/erasure", json={"confirm_email": "oauth@example.com"}, headers=headers
    )
    assert r.status_code == 200
    assert r.get_json()["success"] is True
    assert Profile.objects(user_id=str(oauth_user.id)).count() == 0
    assert FamilyMember.objects(user_id=str(oauth_user.id)).count() == 0


def test_erasure_password_account_ignores_email_confirmation(client, user, auth_headers):
    """A password account must still supply its password — a typed email is not a
    substitute (the password branch is authoritative when password_hash is set)."""
    headers = auth_headers(user)
    _seed_household(client, headers)

    r = client.delete(
        "/api/profile/erasure", json={"confirm_email": "parent@example.com"}, headers=headers
    )
    assert r.status_code == 403
    assert r.get_json() == {"error": "Password verification failed."}
    assert Profile.objects(user_id=str(user.id)).count() == 1


def test_erasure_deletes_profile(client, user, auth_headers):
    headers = auth_headers(user)
    _seed_household(client, headers)
    assert Profile.objects(user_id=str(user.id)).count() == 1

    r = _erase(client, headers)
    assert r.status_code == 200, r.get_json()
    assert r.get_json() == {"success": True, "message": "Account data erased successfully."}
    assert Profile.objects(user_id=str(user.id)).count() == 0


def test_erasure_deletes_family_members(client, user, auth_headers):
    """HARD delete of ALL family members — including the soft-deleted child's
    record (full-severity erasure of children's data, no soft-retention)."""
    headers = auth_headers(user)
    _seed_household(client, headers)
    assert FamilyMember.objects(user_id=str(user.id)).count() == 2

    assert _erase(client, headers).status_code == 200
    assert FamilyMember.objects(user_id=str(user.id)).count() == 0


def test_erasure_deletes_suggestions(client, user, auth_headers):
    """Suggestion (US-E4-API-1) is erased with the rest of the cascade.

    ``importorskip`` is a defensive no-op now the model exists;
    ``test_erasure_skips_missing_models`` proves a genuinely absent model is handled.
    """
    Suggestion = pytest.importorskip("app.models.suggestion").Suggestion
    headers = auth_headers(user)
    _seed_household(client, headers)
    Suggestion(user_id=str(user.id)).save()
    assert Suggestion.objects(user_id=str(user.id)).count() == 1

    assert _erase(client, headers).status_code == 200
    assert Suggestion.objects(user_id=str(user.id)).count() == 0


def test_erasure_deletes_activity_log(client, user, auth_headers):
    """ActivityLog (US-E5-API-1) is erased with the rest of the cascade
    (``importorskip`` is a defensive no-op now the model exists)."""
    ActivityLog = pytest.importorskip("app.models.activity_log").ActivityLog
    headers = auth_headers(user)
    _seed_household(client, headers)
    ActivityLog(user_id=str(user.id)).save()
    assert ActivityLog.objects(user_id=str(user.id)).count() == 1

    assert _erase(client, headers).status_code == 200
    assert ActivityLog.objects(user_id=str(user.id)).count() == 0


def test_erasure_skips_missing_models(client, user, auth_headers):
    """Erasure succeeds even though Suggestion/ActivityLog models are absent.

    The endpoint returns 200 and writes exactly one audit record; the cascade
    silently skips the collections whose models don't exist in this codebase.
    """
    headers = auth_headers(user)
    _seed_household(client, headers)

    r = _erase(client, headers)
    assert r.status_code == 200
    assert r.get_json()["success"] is True
    assert ErasureAudit.objects().count() == 1


def test_erasure_writes_non_personal_audit(client, user, auth_headers):
    """Exactly one audit record, containing no PII (id/email hashed away)."""
    headers = auth_headers(user)
    _seed_household(client, headers)
    assert _erase(client, headers).status_code == 200

    audits = list(ErasureAudit.objects())
    assert len(audits) == 1
    audit = audits[0]
    assert audit.event == "account_erased"
    # Household counts are recorded; the cascade also covers the knowledge base +
    # sync-state collections (0 here since none were seeded), so assert on the
    # household subset rather than exact equality.
    assert audit.deleted_counts["profiles"] == 1
    assert audit.deleted_counts["family_members"] == 2
    assert "knowledge_items" in audit.deleted_counts
    assert "sync_states" in audit.deleted_counts
    # No PII: raw user id / email appear nowhere in the record.
    assert audit.hashed_user_id != str(user.id)
    assert len(audit.hashed_user_id) == 64  # sha256 hex
    serialized = str(audit.to_public_dict())
    assert str(user.id) not in serialized
    assert user.email not in serialized


def test_erasure_invalidates_sessions(client, user, auth_headers):
    """Session invalidation IS implemented (session_epoch bump). The token used
    for the erasure call is dead on its very next request."""
    headers = auth_headers(user)  # minted at epoch 0
    _seed_household(client, headers)

    assert _erase(client, headers).status_code == 200
    # Same token, immediately afterward -> every session signed out.
    assert client.get("/api/profile", headers=headers).status_code == 401
    assert client.get("/api/family-members", headers=headers).status_code == 401


def test_erasure_is_idempotent(client, user, auth_headers):
    """A second erasure (with a fresh post-bump token) is safe and deletes nothing."""
    headers = auth_headers(user)
    _seed_household(client, headers)
    assert _erase(client, headers).status_code == 200

    user.reload()
    fresh = {"Authorization": f"Bearer {issue_session_token(user)}"}
    r = _erase(client, fresh)
    assert r.status_code == 200
    assert ErasureAudit.objects().count() == 2


# --- extended cascade (chat/memory/location/attachments/automation records) ---
#
# Discovered by auditing every model with a user-ownership field: beyond the
# household (Profile/FamilyMember) and knowledge-graph collections already
# covered above, chat history, memory, location, uploaded files, and several
# automation/operational collections (OrchestrationRun, AsyncJob,
# AutomationWorkflow, IosSyncedEvent, AuditLog, BriefCache) all carry
# user-generated content and must be erased too. ConnectedAccount is the one
# owned collection that must NOT be erased (see
# test_erasure_preserves_connected_account_and_user below).


def _seed_full_footprint(user, tmp_path):
    """Seed one row in every additionally-erased collection, plus a real
    on-disk file for the attachment so its removal is a genuine assertion
    (not just a vanished DB row). Returns the ids/paths tests assert against.
    """
    uid = str(user.id)

    convo = Conversation(user_id=uid, title="Trip planning").save()
    ChatMessage(conversation_id=str(convo.id), user_id=uid, role=ROLE_USER,
                text="Book a flight to Rome").save()
    ConversationSummary(conversation_id=str(convo.id), user_id=uid,
                         summary="Discussed a trip to Rome").save()
    ConversationEmbedding(conversation_id=str(convo.id), user_id=uid, qdrant_point_id="pt-1",
                          embedding_model="text-embedding", dimension=768).save()

    file_path = tmp_path / "itinerary.pdf"
    file_path.write_bytes(b"%PDF-1.4 fake")
    ChatAttachment(user_id=uid, conversation_id=str(convo.id), filename="itinerary.pdf",
                   file_path=str(file_path), content_type="application/pdf").save()

    UserMemory(user_id=uid, category="preference", content="Prefers window seats").save()
    UserLocation(user_id=uid, lat=51.5, lng=-0.12).save()

    OrchestrationRun(user_id=uid, conversation_id=str(convo.id),
                      message="Book the flight and hotel").save()
    AsyncJob(user_id=uid, conversation_id=str(convo.id),
             request={"message": "Book the flight"}).save()
    AutomationWorkflow(user_id=uid, name="Weekly digest",
                       natural_language_goal="Email me a summary every Monday").save()
    IosSyncedEvent(user_id=uid, title="Dentist",
                   start_time="2026-08-01T09:00:00", end_time="2026-08-01T09:30:00").save()
    AuditLog(user_id=uid, action_name="calendar_create_event", connector="calendar",
             request_summary="Created an event").save()
    # BriefCache is written via its own cache_set() helper (an atomic
    # upsert), not Document.save() directly -- mirrors how the rest of the
    # codebase writes this collection (see app/brief/brief_service.py).
    cache_set(uid, CACHE_WEATHER, "2026-08-01:51.5,-0.12", {"temp": 20}, 900)

    return {"conversation_id": str(convo.id), "attachment_path": str(file_path)}


def test_erasure_deletes_chat_history(client, user, auth_headers, tmp_path):
    headers = auth_headers(user)
    _seed_household(client, headers)
    _seed_full_footprint(user, tmp_path)
    uid = str(user.id)
    assert Conversation.objects(user_id=uid).count() == 1
    assert ChatMessage.objects(user_id=uid).count() == 1
    assert ConversationSummary.objects(user_id=uid).count() == 1

    assert _erase(client, headers).status_code == 200
    assert Conversation.objects(user_id=uid).count() == 0
    assert ChatMessage.objects(user_id=uid).count() == 0
    assert ConversationSummary.objects(user_id=uid).count() == 0


def test_erasure_deletes_attachments_and_their_files(client, user, auth_headers, tmp_path):
    headers = auth_headers(user)
    _seed_household(client, headers)
    seeded = _seed_full_footprint(user, tmp_path)
    assert ChatAttachment.objects(user_id=str(user.id)).count() == 1
    assert os.path.exists(seeded["attachment_path"])

    assert _erase(client, headers).status_code == 200
    assert ChatAttachment.objects(user_id=str(user.id)).count() == 0
    assert not os.path.exists(seeded["attachment_path"])


def test_erasure_deletes_memories(client, user, auth_headers, tmp_path):
    headers = auth_headers(user)
    _seed_household(client, headers)
    _seed_full_footprint(user, tmp_path)
    assert UserMemory.objects(user_id=str(user.id)).count() == 1

    assert _erase(client, headers).status_code == 200
    assert UserMemory.objects(user_id=str(user.id)).count() == 0


def test_erasure_deletes_location(client, user, auth_headers, tmp_path):
    headers = auth_headers(user)
    _seed_household(client, headers)
    _seed_full_footprint(user, tmp_path)
    assert UserLocation.objects(user_id=str(user.id)).count() == 1

    assert _erase(client, headers).status_code == 200
    assert UserLocation.objects(user_id=str(user.id)).count() == 0


def test_erasure_deletes_conversation_embeddings_and_purges_vectors(
    client, user, auth_headers, tmp_path, monkeypatch,
):
    """The Mongo bookkeeping row AND the live Qdrant purge call are both exercised."""
    calls = []
    monkeypatch.setattr(
        "app.services.erasure_service.vector_search_service",
        types.SimpleNamespace(delete_user=lambda uid: calls.append(uid)),
    )
    headers = auth_headers(user)
    _seed_household(client, headers)
    _seed_full_footprint(user, tmp_path)
    assert ConversationEmbedding.objects(user_id=str(user.id)).count() == 1

    assert _erase(client, headers).status_code == 200
    assert ConversationEmbedding.objects(user_id=str(user.id)).count() == 0
    assert calls == [str(user.id)]


def test_erasure_deletes_automation_records(client, user, auth_headers, tmp_path):
    """Every other user-owned collection discovered during implementation
    (orchestrator runs, async jobs, saved automations, iOS-synced events, the
    connector audit trail, and the brief's cache) also carries user-generated
    content and must be erased."""
    headers = auth_headers(user)
    _seed_household(client, headers)
    _seed_full_footprint(user, tmp_path)
    uid = str(user.id)
    assert OrchestrationRun.objects(user_id=uid).count() == 1
    assert AsyncJob.objects(user_id=uid).count() == 1
    assert AutomationWorkflow.objects(user_id=uid).count() == 1
    assert IosSyncedEvent.objects(user_id=uid).count() == 1
    assert AuditLog.objects(user_id=uid).count() == 1
    assert BriefCache.objects(user_id=uid).count() == 1

    assert _erase(client, headers).status_code == 200
    assert OrchestrationRun.objects(user_id=uid).count() == 0
    assert AsyncJob.objects(user_id=uid).count() == 0
    assert AutomationWorkflow.objects(user_id=uid).count() == 0
    assert IosSyncedEvent.objects(user_id=uid).count() == 0
    assert AuditLog.objects(user_id=uid).count() == 0
    assert BriefCache.objects(user_id=uid).count() == 0


def test_erasure_preserves_connected_account_and_user(
    client, user, auth_headers, connect_account, tmp_path,
):
    """ConnectedAccount (and its encrypted OAuth refresh token) and the User
    document itself must survive erasure -- deliberately out of scope for this
    endpoint; no Google/Microsoft revocation happens here either."""
    headers = auth_headers(user)
    _seed_household(client, headers)
    _seed_full_footprint(user, tmp_path)
    account = connect_account(user, scopes=["calendar"], refresh_token="my-refresh-token")
    stored_token = account.encrypted_refresh_token

    assert _erase(client, headers).status_code == 200

    assert User.objects(id=user.id).count() == 1
    remaining = ConnectedAccount.objects(user_id=str(user.id)).first()
    assert remaining is not None
    assert remaining.encrypted_refresh_token == stored_token
    assert crypto.decrypt(remaining.encrypted_refresh_token) == "my-refresh-token"


def test_erasure_full_footprint_is_idempotent(client, user, auth_headers, tmp_path):
    """Calling erasure twice with the full extended footprint seeded is still
    safe: 200 both times, no exception, and the second call deletes nothing
    further (every collection is already empty by then)."""
    headers = auth_headers(user)
    _seed_household(client, headers)
    _seed_full_footprint(user, tmp_path)

    assert _erase(client, headers).status_code == 200

    user.reload()
    fresh = {"Authorization": f"Bearer {issue_session_token(user)}"}
    r = _erase(client, fresh)
    assert r.status_code == 200
    assert r.get_json()["success"] is True

    audits = list(ErasureAudit.objects().order_by("erased_at"))
    assert len(audits) == 2
    second_counts = audits[1].deleted_counts
    assert all(count == 0 for count in second_counts.values())
