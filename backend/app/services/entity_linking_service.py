"""Bridge from an enriched :class:`KnowledgeItem` to the knowledge graph.

Called by the ingestion pipeline after Phase-2 enrichment. It reads the
STRUCTURED participants from ``item.raw`` (``from``/``to``/``cc``/``attendees``,
a contact's ``self``) — carrying real email addresses — as the strong path, and
the LLM-extracted ``people``/``projects``/``orgs`` strings as a weak,
threshold-gated path. Each participant is resolved to a canonical
:class:`Person` (see :mod:`app.services.entity_resolution_service`) and joined by
an idempotent :class:`EntityLink` edge.

``unlink_knowledge_item`` removes an item's edges when the item is deleted
(``@removed``), so "everything about John" stops surfacing a deleted email.
"""
from __future__ import annotations

import logging

from app.models.entity_link import (
    ENT_ORGANISATION,
    ENT_PERSON,
    ENT_PROJECT,
    REL_ATTENDEE,
    REL_CC,
    REL_MENTIONED,
    REL_RECIPIENT,
    REL_SENDER,
    SRC_KNOWLEDGE_ITEM,
    EntityLink,
)
from app.models.knowledge_item import KnowledgeItem
from app.models.organisation import Organisation
from app.models.person import ORIGIN_CALENDAR, ORIGIN_CONTACT, ORIGIN_EMAIL, ORIGIN_MENTION
from app.models.project import Project
from app.models.types import utcnow
from app.models.user import User
from app.services import entity_resolution_service as resolver

log = logging.getLogger(__name__)

_GENERIC = {"me", "you", "team", "all", "everyone", "someone", "mom", "dad", "them", "us", ""}


def link_knowledge_item(item: KnowledgeItem) -> None:
    """Resolve + link every entity referenced by ``item``. Best-effort per
    participant (one bad mention never aborts the rest)."""
    user = User.objects(id=item.user_id).first()
    if user is None:
        return
    raw = item.raw or {}
    kid = str(item.id)
    occurred = item.item_timestamp

    if item.item_type == "email":
        _link_person(user, kid, raw.get("from"), REL_SENDER, ORIGIN_EMAIL, occurred)
        for p in raw.get("to") or []:
            _link_person(user, kid, p, REL_RECIPIENT, ORIGIN_EMAIL, occurred)
        for p in raw.get("cc") or []:
            _link_person(user, kid, p, REL_CC, ORIGIN_EMAIL, occurred)
    elif item.item_type == "event":
        _link_person(user, kid, raw.get("organizer"), REL_ATTENDEE, ORIGIN_CALENDAR, occurred)
        for p in raw.get("attendees") or []:
            _link_person(user, kid, p, REL_ATTENDEE, ORIGIN_CALENDAR, occurred)
    elif item.item_type == "contact":
        # A contact IS a person — seed the canonical Person authoritatively.
        self_id = dict(raw.get("self") or {})
        # Prefer structured phones from sync; fall back to mobile_phone / phone.
        phones = list(raw.get("phones") or [])
        phone = (
            self_id.get("phone")
            or raw.get("phone")
            or raw.get("mobile_phone")
            or (phones[0] if phones else None)
        )
        if phone and not self_id.get("phone"):
            self_id["phone"] = phone
        _link_person(
            user, kid, self_id, REL_MENTIONED, ORIGIN_CONTACT, occurred,
            source_contact_id=item.source_id,
            company=raw.get("company"),
            extra_phones=phones,
        )

    # Weak path: LLM-extracted mentions (names/emails/projects/orgs).
    for mention in item.people or []:
        _link_person(user, kid, _as_participant(mention), REL_MENTIONED, ORIGIN_MENTION, occurred)
    for name in item.projects or []:
        _link_project(user, kid, name, occurred)
    for name in item.orgs or []:
        _link_org(user, kid, name, occurred)


def _as_participant(mention: str) -> dict | None:
    mention = (mention or "").strip()
    if not mention or mention.lower() in _GENERIC:
        return None
    if "@" in mention:
        return {"name": "", "email": mention}
    return {"name": mention, "email": ""}


def _link_person(user, kid, participant, relation, origin, occurred,
                 source_contact_id=None, company=None, extra_phones=None) -> None:
    if not isinstance(participant, dict):
        return
    name = (participant.get("name") or "").strip()
    email = (participant.get("email") or "").strip()
    phone = (participant.get("phone") or "").strip() or None
    if not name and not email:
        return
    if name.lower() in _GENERIC and not email:
        return
    try:
        # source_provider follows the contact's origin when seeding from sync;
        # email/calendar mentions stay generic (resolver ignores unknown).
        provider = "microsoft" if origin == ORIGIN_CONTACT and source_contact_id else None
        if origin == ORIGIN_CONTACT:
            # Google resourceNames look like people/...; Outlook ids do not.
            if source_contact_id and str(source_contact_id).startswith("people/"):
                provider = "google"
            else:
                provider = "microsoft"
        person, confidence = resolver.resolve_person(
            user, name=name or None, email=email or None, phone=phone,
            origin=origin, source_provider=provider, source_contact_id=source_contact_id,
        )
        if person is None:
            return
        if company:
            from app.services.entity_resolution_service import _augment
            _augment(person, company=company)
        for extra in extra_phones or []:
            if extra and str(extra).strip():
                from app.services.entity_resolution_service import _augment
                _augment(person, phone=str(extra).strip())
        _upsert_edge(str(user.id), kid, ENT_PERSON, str(person.id), relation,
                     occurred, confidence, mention_text=(name or email))
    except Exception as exc:  # noqa: BLE001
        log.warning("entity_linking: person link failed (%s)", exc)


def _link_project(user, kid, name, occurred) -> None:
    name = (name or "").strip()
    if not name:
        return
    try:
        project = Project.objects(user_id=str(user.id), name=name).first()
        if project is None:
            project = Project(user_id=str(user.id), name=name)
            project.save()
        _upsert_edge(str(user.id), kid, ENT_PROJECT, str(project.id), REL_MENTIONED,
                     occurred, 0.5, mention_text=name)
    except Exception as exc:  # noqa: BLE001
        log.warning("entity_linking: project link failed (%s)", exc)


def _link_org(user, kid, name, occurred) -> None:
    name = (name or "").strip()
    if not name:
        return
    try:
        org = Organisation.objects(user_id=str(user.id), name=name).first()
        if org is None:
            org = Organisation(user_id=str(user.id), name=name)
            org.save()
        _upsert_edge(str(user.id), kid, ENT_ORGANISATION, str(org.id), REL_MENTIONED,
                     occurred, 0.5, mention_text=name)
    except Exception as exc:  # noqa: BLE001
        log.warning("entity_linking: org link failed (%s)", exc)


def _upsert_edge(user_id, kid, entity_type, entity_id, relation, occurred, confidence, mention_text) -> None:
    """Idempotent on the unique (user_id, source_id, entity_id, relation) index —
    a re-sync updates the edge rather than duplicating it."""
    EntityLink.objects(
        user_id=user_id, source_id=kid, entity_id=entity_id, relation=relation,
    ).update_one(
        upsert=True,
        set__source_type=SRC_KNOWLEDGE_ITEM,
        set__entity_type=entity_type,
        set__occurred_at=occurred,
        set__confidence=confidence,
        set__mention_text=mention_text,
        set_on_insert__created_at=utcnow(),
    )


def unlink_knowledge_item(user_id: str, knowledge_item_id: str) -> int:
    """Delete all edges originating from a knowledge item (on @removed)."""
    return EntityLink.objects(
        user_id=user_id, source_type=SRC_KNOWLEDGE_ITEM, source_id=knowledge_item_id
    ).delete()
