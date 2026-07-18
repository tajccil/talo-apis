"""Pure transforms from raw Google API JSON into the normalized item shape the
knowledge ingestion pipeline expects — the Google counterpart of
``microsoft/sync_normalizers.py``.

Like the Microsoft ones, these keep STRUCTURED ``{name, email}`` participants in
``raw`` (parsed out of Gmail's ``From``/``To``/``Cc`` headers and a calendar
event's attendees/organizer) because email is the strong cross-application join
key for the knowledge graph.

Output dict shape (identical contract to the Microsoft normalizers):
    {source_id, etag, item_type, item_timestamp (ISO str|None), title,
     text (for embed/extract), raw}
"""
from __future__ import annotations

from datetime import datetime, timezone
from email.utils import getaddresses, parseaddr


def _addr(pair) -> dict | None:
    """``(name, email)`` → ``{name, email}`` with email lowercased."""
    name, email = pair
    email = (email or "").strip().lower()
    name = (name or "").strip()
    if not email and not name:
        return None
    return {"name": name, "email": email}


def _parse_one(value: str | None) -> dict | None:
    if not value:
        return None
    return _addr(parseaddr(value))


def _parse_many(value: str | None) -> list[dict]:
    if not value:
        return []
    out = []
    for pair in getaddresses([value]):
        a = _addr(pair)
        if a:
            out.append(a)
    return out


def _headers(raw: dict) -> dict:
    return {
        (h.get("name") or "").lower(): h.get("value")
        for h in ((raw.get("payload") or {}).get("headers") or [])
    }


def _epoch_ms_to_iso(value) -> str | None:
    try:
        return datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc).isoformat()
    except (TypeError, ValueError):
        return None


def _join(*parts) -> str:
    return "\n".join(p for p in parts if p and str(p).strip()).strip()


def normalize_message(raw: dict) -> dict | None:
    """Raw Gmail ``messages.get`` (format=metadata) → normalized item."""
    if not isinstance(raw, dict) or not raw.get("id"):
        return None
    h = _headers(raw)
    sender = _parse_one(h.get("from"))
    subject = h.get("subject") or "(no subject)"
    snippet = raw.get("snippet") or ""
    ts = _epoch_ms_to_iso(raw.get("internalDate"))
    return {
        "source_id": raw["id"],
        "etag": str(raw.get("historyId") or ""),
        "item_type": "email",
        "item_timestamp": ts,
        "title": subject,
        "text": _join(subject, snippet),
        "raw": {
            "from": sender,
            "to": _parse_many(h.get("to")),
            "cc": _parse_many(h.get("cc")),
            "subject": subject,
            "snippet": snippet,
            "received_at": ts,
            "thread_id": raw.get("threadId"),
            "is_read": "UNREAD" not in (raw.get("labelIds") or []),
            "provider": "google",
        },
    }


def _g_person(obj) -> dict | None:
    if not isinstance(obj, dict):
        return None
    email = (obj.get("email") or "").strip().lower()
    name = (obj.get("displayName") or "").strip()
    if not email and not name:
        return None
    return {"name": name, "email": email}


def normalize_event(raw: dict) -> dict | None:
    """Raw Google Calendar ``events.list`` item → normalized item."""
    if not isinstance(raw, dict) or not raw.get("id"):
        return None
    subject = raw.get("summary") or "(no title)"
    start = (raw.get("start") or {})
    start_val = start.get("dateTime") or start.get("date")
    end = (raw.get("end") or {})
    location = raw.get("location") or ""
    description = raw.get("description") or ""
    attendees = [p for p in (_g_person(a) for a in (raw.get("attendees") or [])) if p]
    return {
        "source_id": raw["id"],
        "etag": raw.get("etag"),
        "item_type": "event",
        "item_timestamp": start_val,
        "title": subject,
        "text": _join(subject, location, description[:2000]),
        "raw": {
            "subject": subject,
            "snippet": description[:2000],
            "location": location,
            "organizer": _g_person(raw.get("organizer")),
            "attendees": attendees,
            "start": start_val,
            "end": end.get("dateTime") or end.get("date"),
            "is_recurring": bool(raw.get("recurrence")),
            "provider": "google",
        },
    }
