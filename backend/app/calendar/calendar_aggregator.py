"""Unified calendar events across all connected providers (US-E1-API-5).

This is the canonical event feed the Daily Brief (US-E3-API-1) and the native
week view build on, so the shape it emits is the shape everything downstream
expects:

    {"id", "title", "start_time", "end_time", "location", "provider"}

Design (per the ticket): the core ``merge_events`` takes a list of independent
source-fetcher callables and merges/dedupes/sorts them generically. Each source
is wrapped in try/except so one provider failing (e.g. a Graph timeout) still
returns everyone else's events — never a total failure. Sources that don't exist
yet simply aren't added; nothing here is hardcoded to "Google only".
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Callable

from flask import current_app

from app.automation import tool_registry
from app.integrations.core import permission_policy as pp
from app.integrations.microsoft import calendar_connector as ms_calendar
from app.models import ConnectedAccount, IosSyncedEvent
from app.models.types import utcnow

# Dedup keeps one event per (start_time, title); when providers collide we keep
# the higher-priority provider. Order is arbitrary but consistent.
_PROVIDER_RANK = {"google": 0, "microsoft": 1, "ios": 2}


def _iso(value) -> str:
    return value.isoformat() if isinstance(value, datetime) else str(value)


def _normalize_google(event: dict) -> dict:
    start = event.get("start") or {}
    end = event.get("end") or {}
    return {
        "id": event.get("id"),
        "title": event.get("summary"),
        # Timed events carry dateTime; all-day events carry date.
        "start_time": start.get("dateTime") or start.get("date"),
        "end_time": end.get("dateTime") or end.get("date"),
        "location": event.get("location"),
        "provider": "google",
    }


def _google_events(user, start, end) -> list[dict]:
    result = tool_registry.run_read(user, "calendar_list_events", {
        "time_min": _iso(start),
        "time_max": _iso(end),
        "max_results": 50,
    })
    return [_normalize_google(e) for e in result.get("events", [])]


def _ios_events(user, start, end) -> list[dict]:
    rows = IosSyncedEvent.objects(user_id=str(user.id), deleted_at=None)
    return [row.to_unified_dict() for row in rows]


def _sources_for(user, start, end) -> list[Callable[[], list[dict]]]:
    """Build the fetcher list from whatever the user actually has connected."""
    sources: list[Callable[[], list[dict]]] = []

    if pp.has_service(user, "calendar"):  # Google Calendar via OAuth
        sources.append(lambda: _google_events(user, start, end))

    for account in ConnectedAccount.objects(user_id=str(user.id), provider="microsoft"):
        sources.append(lambda a=account: ms_calendar.list_events(a, start, end))

    # iOS device events are always considered (returns [] when none synced).
    sources.append(lambda: _ios_events(user, start, end))
    return sources


def merge_events(sources: list[Callable[[], list[dict]]]) -> list[dict]:
    """Fetch every source (resiliently), dedupe by (start,title), sort by start."""
    collected: list[dict] = []
    for fetch in sources:
        try:
            collected.extend(fetch() or [])
        except Exception as exc:  # noqa: BLE001 — one provider must not sink the rest
            current_app.logger.warning("Calendar source failed, skipping: %s", exc)
            continue

    best: dict[tuple, dict] = {}
    for event in collected:
        key = ((event.get("start_time") or ""), (event.get("title") or "").strip().lower())
        incumbent = best.get(key)
        if incumbent is None or _rank(event) < _rank(incumbent):
            best[key] = event

    return sorted(best.values(), key=lambda e: (e.get("start_time") or ""))


def _rank(event: dict) -> int:
    return _PROVIDER_RANK.get(event.get("provider"), 99)


def get_unified_events(user, start=None, end=None) -> list[dict]:
    """Merged, deduped, time-sorted events for the user in the [start, end] window.

    ``start``/``end`` are ISO 8601 strings (or datetimes); when omitted, defaults
    to a 7-day window from now so the endpoint is usable without params.
    """
    if not start:
        start = utcnow().replace(microsecond=0)
    if not end:
        base = start if isinstance(start, datetime) else utcnow()
        end = (base + timedelta(days=7)).replace(microsecond=0)
    return merge_events(_sources_for(user, _iso(start), _iso(end)))
