"""Read-side of the knowledge graph: person/project-centric joins over
:class:`EntityLink` + :class:`KnowledgeItem`. This is the interface the
retrieval subsystem consumes — it never touches the edge/model layout directly.

All lookups are read-only (no Person creation — that's the resolver's job during
ingestion) and user-scoped.
"""
from __future__ import annotations

import re

from app.models.entity_link import ENT_PERSON, ENT_PROJECT, EntityLink
from app.models.knowledge_item import KnowledgeItem
from app.models.person import STATUS_ACTIVE, Person
from app.models.project import Project


def _norm(text: str | None) -> str:
    return re.sub(r"\s+", " ", (text or "").strip()).casefold()


def resolve_person(user, name: str | None = None, email: str | None = None) -> Person | None:
    """Look up a canonical Person by email (strong) or name — no creation."""
    user_id = str(user.id)
    if email:
        hit = Person.objects(user_id=user_id, status=STATUS_ACTIVE, emails=email.strip().lower()).first()
        if hit:
            return hit
    if name:
        norm = _norm(name)
        for p in Person.objects(user_id=user_id, status=STATUS_ACTIVE):
            if norm in {_norm(n) for n in ([p.display_name] + list(p.names or []))}:
                return p
    return None


def search_persons(user, query: str, limit: int = 10) -> list[Person]:
    """Substring match on name/email — for "who is John?" style lookups."""
    q = _norm(query)
    if not q:
        return []
    out = []
    for p in Person.objects(user_id=str(user.id), status=STATUS_ACTIVE):
        haystack = _norm(" ".join([p.display_name or ""] + list(p.names or []) + list(p.emails or [])))
        if q in haystack:
            out.append(p)
            if len(out) >= limit:
                break
    return out


def _item_ids_for_entity(user_id, entity_type, entity_id, limit, min_confidence):
    links = (
        EntityLink.objects(user_id=user_id, entity_type=entity_type, entity_id=str(entity_id))
        .order_by("-occurred_at")
    )
    ids, seen = [], set()
    for link in links:
        if (link.confidence or 0.0) < min_confidence:
            continue
        if link.source_id in seen:
            continue
        seen.add(link.source_id)
        ids.append(link.source_id)
        if len(ids) >= limit * 3:  # over-fetch; deleted items are filtered below
            break
    return ids


def person_knowledge(user, person_id, *, limit: int = 20, source_types=None,
                     min_confidence: float = 0.0) -> list[KnowledgeItem]:
    """Everything about a person, newest-first, across all sources."""
    user_id = str(user.id)
    ids = _item_ids_for_entity(user_id, ENT_PERSON, person_id, limit, min_confidence)
    return _hydrate(user_id, ids, limit, source_types)


def project_knowledge(user, project_id, *, limit: int = 20, source_types=None) -> list[KnowledgeItem]:
    user_id = str(user.id)
    ids = _item_ids_for_entity(user_id, ENT_PROJECT, project_id, limit, 0.0)
    return _hydrate(user_id, ids, limit, source_types)


def _hydrate(user_id, ids, limit, source_types) -> list[KnowledgeItem]:
    if not ids:
        return []
    query = KnowledgeItem.objects(user_id=user_id, id__in=ids, is_deleted=False)
    if source_types:
        query = query.filter(source__in=list(source_types))
    by_id = {str(it.id): it for it in query}
    ordered = [by_id[i] for i in ids if i in by_id]  # preserve edge recency order
    return ordered[:limit]


def project_members(user, project_id) -> list[Person]:
    """Persons linked to the same knowledge items as a project (its people)."""
    user_id = str(user.id)
    item_ids = {
        link.source_id
        for link in EntityLink.objects(user_id=user_id, entity_type=ENT_PROJECT, entity_id=str(project_id))
    }
    if not item_ids:
        return []
    person_ids = {
        link.entity_id
        for link in EntityLink.objects(
            user_id=user_id, entity_type=ENT_PERSON, source_id__in=list(item_ids)
        )
    }
    return list(Person.objects(user_id=user_id, id__in=list(person_ids), status=STATUS_ACTIVE))


def resolve_project(user, name: str) -> Project | None:
    norm = _norm(name)
    for p in Project.objects(user_id=str(user.id)):
        if norm == _norm(p.name) or norm in {_norm(a) for a in (p.aliases or [])}:
            return p
    return None


def entities_for_item(user, source_id) -> dict:
    """The people/projects/orgs linked to one knowledge item."""
    user_id = str(user.id)
    links = EntityLink.objects(user_id=user_id, source_type="knowledge_item", source_id=str(source_id))
    people_ids = [l.entity_id for l in links if l.entity_type == ENT_PERSON]
    project_ids = [l.entity_id for l in links if l.entity_type == ENT_PROJECT]
    return {
        "people": list(Person.objects(user_id=user_id, id__in=people_ids)),
        "projects": list(Project.objects(user_id=user_id, id__in=project_ids)),
    }


def top_people(user, limit: int = 10) -> list[dict]:
    """People ranked by interaction count (derived from edges, not a counter)."""
    user_id = str(user.id)
    counts: dict[str, int] = {}
    for link in EntityLink.objects(user_id=user_id, entity_type=ENT_PERSON):
        counts[link.entity_id] = counts.get(link.entity_id, 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)[:limit]
    persons = {str(p.id): p for p in Person.objects(user_id=user_id, id__in=[pid for pid, _ in ranked], status=STATUS_ACTIVE)}
    return [
        {"person": persons[pid], "interactions": n}
        for pid, n in ranked if pid in persons
    ]
