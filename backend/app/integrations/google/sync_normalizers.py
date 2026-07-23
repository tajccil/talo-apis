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

import base64
import html as _html
import re
from datetime import datetime, timezone
from email.utils import getaddresses, parseaddr

# Cap the body text embedded/searched at sync time -- a full transcript isn't
# needed for semantic recall, and keeps Qdrant payloads/embedding calls bounded.
_MAX_EMBEDDED_BODY_CHARS = 4000


def _html_to_text(markup: str) -> str:
    """A minimal, dependency-free HTML-to-text fallback for HTML-only emails
    (no text/plain part). Not a real renderer -- just enough to embed/search
    readable prose instead of raw markup. Shared with gmail_connector.py's
    live message-reading path so there's one implementation, not two."""
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", markup, flags=re.I | re.S)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"</p>", "\n\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = _html.unescape(text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _walk_message_payload(payload: dict, out: dict) -> None:
    """Recursively collect the first text/plain part, the first text/html
    part, and every attachment's metadata from a Gmail message payload -- one
    walk handles multipart/mixed (body + attachments) and
    multipart/alternative (plain + html) trees alike. An attachment part is
    identified by having ``body.attachmentId`` (real inline body parts carry
    their bytes directly in ``body.data`` instead). Shared by the live
    message-read path (gmail_connector.py) and the background sync path
    (normalize_message below) so there's exactly one implementation."""
    mime = payload.get("mimeType", "")
    body = payload.get("body") or {}
    attachment_id = body.get("attachmentId")
    if attachment_id:
        out["attachments"].append({
            "attachment_id": attachment_id,
            "filename": payload.get("filename") or "",
            "mime_type": mime,
            "size": body.get("size", 0),
        })
    else:
        data = body.get("data")
        if data and mime.startswith("text/plain") and not out["text"]:
            out["text"] = base64.urlsafe_b64decode(data.encode("ascii")).decode("utf-8", errors="replace")
        elif data and mime.startswith("text/html") and not out["html"]:
            out["html"] = base64.urlsafe_b64decode(data.encode("ascii")).decode("utf-8", errors="replace")
    for part in payload.get("parts", []) or []:
        _walk_message_payload(part, out)


def extract_message_content(payload: dict) -> dict:
    """``{"text": str, "html": str, "attachments": [...]}`` for a Gmail
    message payload."""
    out = {"text": "", "html": "", "attachments": []}
    _walk_message_payload(payload, out)
    return out


def message_body_and_attachments(payload: dict) -> tuple[str, str | None, list[dict]]:
    """(body_text, body_html_or_None, attachments) -- body_text prefers the
    plain-text part, falling back to a stripped-down rendering of the HTML
    part for HTML-only emails."""
    content = extract_message_content(payload)
    body_text = content["text"] or (_html_to_text(content["html"]) if content["html"] else "")
    return body_text, (content["html"] or None), content["attachments"]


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
    """Raw Gmail ``messages.get`` (format=full) → normalized item.

    Embeds the full plain-text body (capped, see _MAX_EMBEDDED_BODY_CHARS),
    not just the short snippet -- same one-HTTP-call-per-message cost as
    before (the sync fetch already needs ``format=full`` to get attachment
    metadata for anything else), just a larger response payload. Attachment
    CONTENT is deliberately never extracted/embedded here -- that stays a
    live, on-demand read (see email_flow.py) rather than a per-sync-tick cost.
    """
    if not isinstance(raw, dict) or not raw.get("id"):
        return None
    h = _headers(raw)
    sender = _parse_one(h.get("from"))
    subject = h.get("subject") or "(no subject)"
    snippet = raw.get("snippet") or ""
    payload = raw.get("payload") or {}
    body_text, _body_html, attachments = message_body_and_attachments(payload)
    embedded_body = (body_text or snippet)[:_MAX_EMBEDDED_BODY_CHARS]
    ts = _epoch_ms_to_iso(raw.get("internalDate"))
    return {
        "source_id": raw["id"],
        "etag": str(raw.get("historyId") or ""),
        "item_type": "email",
        "item_timestamp": ts,
        "title": subject,
        "text": _join(subject, embedded_body),
        "raw": {
            "from": sender,
            "to": _parse_many(h.get("to")),
            "cc": _parse_many(h.get("cc")),
            "subject": subject,
            "snippet": snippet,
            "has_attachments": bool(attachments),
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


def normalize_contact(raw: dict) -> dict | None:
    """People API person → knowledge item; persists every ``phoneNumbers`` value."""
    import logging

    if not isinstance(raw, dict):
        return None
    source_id = raw.get("resourceName") or raw.get("id")
    if not source_id:
        return None
    names = raw.get("names") or []
    n0 = names[0] if names else {}
    name = (
        n0.get("displayName")
        or _join(n0.get("givenName"), n0.get("familyName"))
        or "(no name)"
    )
    emails = [
        (e.get("value") or "").strip().lower()
        for e in (raw.get("emailAddresses") or [])
        if (e.get("value") or "").strip()
    ]
    phones: list[str] = []
    seen: set[str] = set()
    for p in raw.get("phoneNumbers") or []:
        value = (p.get("value") or "").strip()
        if value and value not in seen:
            seen.add(value)
            phones.append(value)
    orgs = raw.get("organizations") or []
    company = (orgs[0].get("name") if orgs else "") or ""
    title = (orgs[0].get("title") if orgs else "") or ""
    primary_email = emails[0] if emails else ""
    logging.getLogger(__name__).info(
        "contacts.normalize.google id=%s phones=%d saved=%s",
        source_id, len(phones), phones[:5],
    )
    self_id = {"name": name, "email": primary_email}
    if phones:
        self_id["phone"] = phones[0]
    return {
        "source_id": source_id,
        "etag": raw.get("etag"),
        "item_type": "contact",
        "item_timestamp": None,
        "title": name,
        "text": _join(name, company, title, *phones),
        "raw": {
            "self": self_id,
            "name": name,
            "given_name": n0.get("givenName"),
            "surname": n0.get("familyName"),
            "emails": emails,
            "phone": phones[0] if phones else None,
            "phones": phones,
            "mobile_phone": phones[0] if phones else None,
            "company": company,
            "title": title,
            "provider": "google",
        },
    }
