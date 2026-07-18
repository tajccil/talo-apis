"""Resolve a mention — a ``{name, email}`` participant, a synced Contact, or a
free-text name — to a canonical :class:`Person` for a user.

Resolution is strongest-key-first and deliberately conservative about merging,
because a WRONG merge fuses two real people (high-severity) while a duplicate is
cheap and reversible:

1. **Email exact** — the strong cross-application join (confidence 1.0). An
   email sender, a calendar attendee, and a Contact all carrying the same
   address collapse onto one Person.
2. **Contact id** — a Person previously seeded from this Outlook contact.
3. **Name exact / alias** — exactly one active candidate (confidence ~0.7).
4. **Name fuzzy** (stdlib ``difflib``, no new dependency) — one clear winner
   above threshold AND with a margin over the runner-up.
5. **Ambiguous** (several plausible, no strong key) — NEVER auto-merge; create a
   new low-confidence Person for later review.
6. **No match** — create a new Person (confidence by origin).

Creation is serialized per (user, email) with the existing Mongo
:mod:`app.integrations.core.token_lock` so two concurrent syncs (mail + calendar)
don't both create a Person for the same address; the lock is best-effort (a
missed lock at worst yields a duplicate a later merge sweep can fold).
"""
from __future__ import annotations

import logging
import re
import uuid
from difflib import SequenceMatcher

from app.integrations.core import token_lock
from app.models.person import (
    ORIGIN_CONTACT,
    ORIGIN_MENTION,
    STATUS_ACTIVE,
    Person,
)
from app.models.entity_link import EntityLink
from app.models.types import utcnow

log = logging.getLogger(__name__)

_FUZZY_THRESHOLD = 0.87
_FUZZY_MARGIN = 0.08
_ORIGIN_CONFIDENCE = {"contact": 1.0, "email": 0.9, "calendar": 0.85, "mention": 0.45}
_LOCK_TTL = 10.0


def _norm_email(email: str | None) -> str:
    return (email or "").strip().lower()


def _norm_name(name: str | None) -> str:
    return re.sub(r"\s+", " ", (name or "").strip()).casefold()


def resolve_person(user, *, name: str | None = None, email: str | None = None,
                   phone: str | None = None, origin: str = ORIGIN_MENTION,
                   source_provider: str | None = None,
                   source_contact_id: str | None = None) -> tuple[Person | None, float]:
    """Resolve to a canonical Person, creating one if needed. Returns
    ``(person, confidence)`` — ``(None, 0.0)`` only when there's nothing to
    resolve (no email and no usable name)."""
    user_id = str(user.id)
    email = _norm_email(email)
    norm_name = _norm_name(name)
    if not email and not norm_name:
        return None, 0.0

    # 1) Email strong key.
    if email:
        existing = Person.objects(user_id=user_id, status=STATUS_ACTIVE, emails=email).first()
        if existing is not None:
            _augment(existing, name=name, phone=phone, company=None)
            return existing, 1.0

    # 2) Contact id (a previously-seeded contact Person).
    if source_contact_id:
        by_contact = Person.objects(
            user_id=user_id, status=STATUS_ACTIVE, source_contact_id=source_contact_id
        ).first()
        if by_contact is not None:
            _augment(by_contact, name=name, phone=phone, email=email)
            return by_contact, 0.95

    # 3/4) Name match (exact/alias, then fuzzy) — only when there's no email hit.
    if norm_name:
        candidates = list(Person.objects(user_id=user_id, status=STATUS_ACTIVE))
        # When an email was supplied but didn't match above, a name match may only
        # resolve onto a NAME-ONLY person (no emails). Attaching this email to a
        # person who already has a DIFFERENT email would fuse two distinct people
        # (the high-severity false-merge) — create a new Person instead.
        if email:
            candidates = [p for p in candidates if not (p.emails or [])]
        exact = [p for p in candidates if norm_name in {_norm_name(n) for n in ([p.display_name] + list(p.names or []))}]
        if len(exact) == 1:
            _augment(exact[0], email=email, phone=phone)
            return exact[0], 0.7
        if not exact:
            best, best_score, runner = _fuzzy_best(norm_name, candidates)
            if best is not None and best_score >= _FUZZY_THRESHOLD and (best_score - runner) >= _FUZZY_MARGIN:
                _augment(best, email=email, phone=phone)
                return best, round(best_score * 0.8, 3)
        # else: ambiguous exact (>1) — fall through to create a provisional Person.

    # 5/6) Create (serialized on the email so concurrent syncs don't double-create).
    return _create_person(user_id, name, email, phone, origin, source_provider, source_contact_id), \
        _ORIGIN_CONFIDENCE.get(origin, 0.45)


def _fuzzy_best(norm_name: str, candidates: list[Person]):
    best = None
    best_score = 0.0
    runner = 0.0
    for p in candidates:
        score = max(
            (SequenceMatcher(None, norm_name, _norm_name(n)).ratio()
             for n in ([p.display_name] + list(p.names or [])) if n),
            default=0.0,
        )
        if score > best_score:
            runner = best_score
            best, best_score = p, score
        elif score > runner:
            runner = score
    return best, best_score, runner


def _create_person(user_id, name, email, phone, origin, source_provider, source_contact_id) -> Person:
    display = (name or "").strip() or (email or "Unknown")
    lock_key = f"person_resolve:{user_id}:{email}" if email else None
    owner = uuid.uuid4().hex
    locked = False
    if lock_key:
        try:
            locked = token_lock.acquire(lock_key, ttl_seconds=_LOCK_TTL, owner=owner)
            if locked:
                # Re-check under the lock — another sync may have just created it.
                existing = Person.objects(user_id=user_id, status=STATUS_ACTIVE, emails=email).first()
                if existing is not None:
                    return existing
        except Exception:  # noqa: BLE001 — locking is an optimization, never load-bearing
            locked = False
    try:
        person = Person(
            user_id=user_id,
            display_name=display,
            names=[name.strip()] if name and name.strip() else [],
            emails=[email] if email else [],
            phones=[phone.strip()] if phone and phone.strip() else [],
            origin=origin,
            source_provider=source_provider,
            source_contact_id=source_contact_id,
            confidence=_ORIGIN_CONFIDENCE.get(origin, 0.45),
        )
        person.save()
        return person
    finally:
        if locked and lock_key:
            try:
                token_lock.release(lock_key, owner)
            except Exception:  # noqa: BLE001
                pass


def _augment(person: Person, *, name=None, email=None, phone=None, company=None) -> None:
    """Enrich an existing Person with any new alias/email/phone from a fresh
    mention, without overwriting existing identity."""
    changed = False
    if name and name.strip():
        norm = _norm_name(name)
        if norm not in {_norm_name(n) for n in person.names or []} and norm != _norm_name(person.display_name):
            person.names = list(person.names or []) + [name.strip()]
            changed = True
    if email and email not in set(person.emails or []):
        person.emails = list(person.emails or []) + [email]
        changed = True
    if phone and phone.strip() and phone.strip() not in set(person.phones or []):
        person.phones = list(person.phones or []) + [phone.strip()]
        changed = True
    if company and not person.company:
        person.company = company
        changed = True
    if changed:
        person.updated_at = utcnow()
        person.save()


def merge_persons(user, survivor: Person, other: Person) -> Person:
    """Fold ``other`` into ``survivor`` (non-destructive): union identity fields,
    repoint all of ``other``'s edges, mark ``other`` merged. Reversible via
    ``merged_into``."""
    if str(survivor.id) == str(other.id):
        return survivor
    user_id = str(user.id)
    survivor.emails = sorted(set(survivor.emails or []) | set(other.emails or []))
    survivor.phones = sorted(set(survivor.phones or []) | set(other.phones or []))
    survivor.names = sorted(set(survivor.names or []) | set(other.names or []) | {other.display_name})
    survivor.company = survivor.company or other.company
    survivor.title = survivor.title or other.title
    survivor.source_contact_id = survivor.source_contact_id or other.source_contact_id
    survivor.updated_at = utcnow()
    survivor.save()

    EntityLink.objects(user_id=user_id, entity_type="person", entity_id=str(other.id)).update(
        set__entity_id=str(survivor.id)
    )
    other.status = "merged"
    other.merged_into = str(survivor.id)
    other.updated_at = utcnow()
    other.save()
    return survivor
