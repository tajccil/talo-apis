"""The Personal Context Engine — a structured profile of the user assembled on
read from the knowledge graph + existing stores. This is the "precise answers"
half of the assistant's memory (contact details, recurring meetings, routines);
the vector store is the "semantic understanding" half.

Nothing new is persisted: people/projects come from the graph
(:mod:`app.services.entity_query_service`), recurring meetings are derived from
calendar :class:`KnowledgeItem`s, and routines/preferences/important-places
reuse :class:`UserMemory` under reserved categories. Household identity comes
from :class:`Profile`.
"""
from __future__ import annotations

import logging

from app.models.knowledge_item import KnowledgeItem
from app.models.profile import Profile
from app.models.project import STATUS_ACTIVE as PROJECT_ACTIVE, Project
from app.models.user_memory import STATUS_ACTIVE as MEMORY_ACTIVE, UserMemory
from app.services import entity_query_service

log = logging.getLogger(__name__)

# UserMemory categories that make up the structured context profile.
CONTEXT_CATEGORIES = ("routine", "preference", "location")


def personal_context_snapshot(user, *, top_people: int = 8, max_meetings: int = 8) -> dict:
    """Structured profile for prompt injection / the daily brief. Never raises —
    each section degrades to empty on failure."""
    user_id = str(user.id)
    snapshot = {
        "people": [],
        "active_projects": [],
        "recurring_meetings": [],
        "routines": [],
        "preferences": [],
        "locations": [],
        "household": None,
    }

    try:
        snapshot["people"] = [
            {
                "display_name": row["person"].display_name,
                "emails": list(row["person"].emails or []),
                "company": row["person"].company,
                "interactions": row["interactions"],
            }
            for row in entity_query_service.top_people(user, limit=top_people)
        ]
    except Exception as exc:  # noqa: BLE001
        log.warning("personal_context: people failed (%s)", exc)

    try:
        snapshot["active_projects"] = [
            p.name for p in Project.objects(user_id=user_id, status=PROJECT_ACTIVE).limit(20)
        ]
    except Exception as exc:  # noqa: BLE001
        log.warning("personal_context: projects failed (%s)", exc)

    try:
        seen = set()
        meetings = []
        events = (
            KnowledgeItem.objects(user_id=user_id, item_type="event", is_deleted=False)
            .order_by("-item_timestamp")
        )
        for ev in events:
            if not (ev.raw or {}).get("is_recurring"):
                continue
            title = ev.title or "(meeting)"
            if title in seen:
                continue
            seen.add(title)
            meetings.append({"title": title, "attendees": [a.get("email") for a in (ev.raw or {}).get("attendees", [])]})
            if len(meetings) >= max_meetings:
                break
        snapshot["recurring_meetings"] = meetings
    except Exception as exc:  # noqa: BLE001
        log.warning("personal_context: recurring meetings failed (%s)", exc)

    try:
        for mem in UserMemory.objects(user_id=user_id, status=MEMORY_ACTIVE, category__in=list(CONTEXT_CATEGORIES)):
            key = {"routine": "routines", "preference": "preferences", "location": "locations"}[mem.category]
            snapshot[key].append(mem.content)
    except Exception as exc:  # noqa: BLE001
        log.warning("personal_context: memory categories failed (%s)", exc)

    try:
        profile = Profile.objects(user_id=user_id, deleted_at=None).first()
        if profile is not None:
            snapshot["household"] = profile.to_public_dict()
    except Exception as exc:  # noqa: BLE001
        log.warning("personal_context: profile failed (%s)", exc)

    return snapshot
