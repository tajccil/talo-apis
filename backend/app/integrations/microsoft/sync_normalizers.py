"""Pure transforms from raw Microsoft Graph JSON into the normalized item shape
the knowledge ingestion pipeline expects.

These are deliberately SEPARATE from the connectors' existing ``_normalize``
functions (in ``mail_connector`` / ``calendar_connector`` / etc.), which rename
fields and DROP structured participants (``toRecipients``, attendee emails) —
fine for a one-shot read, fatal for entity resolution. The sync normalizers keep
STRUCTURED ``{name, email}`` participants in ``raw`` because email is the strong
cross-application join key for the knowledge graph.

Every function returns a dict:
    {source_id, etag, item_type, item_timestamp (ISO str|None), title,
     text (for embed/extract), raw (structured normalized content)}
or ``None`` to skip the item.
"""
from __future__ import annotations


def _email_addr(obj: dict | None) -> dict | None:
    """Graph ``{"emailAddress": {"name","address"}}`` → ``{"name","email"}``."""
    if not isinstance(obj, dict):
        return None
    ea = obj.get("emailAddress") if "emailAddress" in obj else obj
    if not isinstance(ea, dict):
        return None
    email = (ea.get("address") or "").strip().lower()
    name = (ea.get("name") or "").strip()
    if not email and not name:
        return None
    return {"name": name, "email": email}


def _email_list(items) -> list[dict]:
    out = []
    for it in items or []:
        addr = _email_addr(it)
        if addr:
            out.append(addr)
    return out


def _join(*parts) -> str:
    return "\n".join(p for p in parts if p and str(p).strip()).strip()


def normalize_message(raw: dict) -> dict | None:
    if not isinstance(raw, dict) or not raw.get("id"):
        return None
    sender = _email_addr(raw.get("from"))
    to = _email_list(raw.get("toRecipients"))
    cc = _email_list(raw.get("ccRecipients"))
    subject = raw.get("subject") or "(no subject)"
    snippet = raw.get("bodyPreview") or ""
    return {
        "source_id": raw["id"],
        "etag": raw.get("@odata.etag"),
        "item_type": "email",
        "item_timestamp": raw.get("receivedDateTime"),
        "title": subject,
        "text": _join(subject, snippet),
        "raw": {
            "from": sender,
            "to": to,
            "cc": cc,
            "subject": subject,
            "snippet": snippet,
            "received_at": raw.get("receivedDateTime"),
            "is_read": raw.get("isRead"),
            "importance": raw.get("importance"),
            "conversation_id": raw.get("conversationId"),
        },
    }


def normalize_event(raw: dict) -> dict | None:
    if not isinstance(raw, dict) or not raw.get("id"):
        return None
    subject = raw.get("subject") or "(no title)"
    snippet = raw.get("bodyPreview") or ""
    location = ((raw.get("location") or {}).get("displayName")) or ""
    organizer = _email_addr(raw.get("organizer"))
    attendees = _email_list(raw.get("attendees"))
    start = (raw.get("start") or {}).get("dateTime")
    return {
        "source_id": raw["id"],
        "etag": raw.get("@odata.etag"),
        "item_type": "event",
        "item_timestamp": start,
        "title": subject,
        "text": _join(subject, location, snippet),
        "raw": {
            "subject": subject,
            "snippet": snippet,
            "location": location,
            "organizer": organizer,
            "attendees": attendees,
            "start": start,
            "end": (raw.get("end") or {}).get("dateTime"),
            "is_recurring": bool(raw.get("recurrence")),
            "type": raw.get("type"),
        },
    }


def normalize_contact(raw: dict) -> dict | None:
    """Graph contact → knowledge item; persist mobile + business + home phones."""
    import logging

    if not isinstance(raw, dict) or not raw.get("id"):
        return None
    name = raw.get("displayName") or _join(raw.get("givenName"), raw.get("surname")) or "(no name)"
    emails = _email_list(raw.get("emailAddresses"))
    primary_email = emails[0]["email"] if emails else ""
    company = raw.get("companyName") or ""
    title = raw.get("jobTitle") or ""
    phones: list[str] = []
    seen: set[str] = set()
    mobile = (raw.get("mobilePhone") or "").strip()
    if mobile:
        seen.add(mobile)
        phones.append(mobile)
    for key in ("businessPhones", "homePhones"):
        for v in raw.get(key) or []:
            value = (v or "").strip()
            if value and value not in seen:
                seen.add(value)
                phones.append(value)
    logging.getLogger(__name__).info(
        "contacts.normalize.outlook id=%s phones=%d saved=%s",
        raw.get("id"), len(phones), phones[:5],
    )
    self_id = {"name": name, "email": primary_email}
    if phones:
        self_id["phone"] = phones[0]
    return {
        "source_id": raw["id"],
        "etag": raw.get("@odata.etag"),
        "item_type": "contact",
        "item_timestamp": raw.get("lastModifiedDateTime"),
        "title": name,
        "text": _join(name, company, title, *phones),
        "raw": {
            "self": self_id,
            "name": name,
            "given_name": raw.get("givenName"),
            "surname": raw.get("surname"),
            "emails": [e["email"] for e in emails if e["email"]],
            "mobile_phone": mobile or None,
            "phone": phones[0] if phones else None,
            "phones": phones,
            "business_phones": [v for v in (raw.get("businessPhones") or []) if v],
            "home_phones": [v for v in (raw.get("homePhones") or []) if v],
            "company": company,
            "title": title,
        },
    }


def normalize_task(raw: dict) -> dict | None:
    if not isinstance(raw, dict) or not raw.get("id"):
        return None
    title = raw.get("title") or "(untitled task)"
    body = ((raw.get("body") or {}).get("content")) or ""
    status = raw.get("status")
    due = (raw.get("dueDateTime") or {}).get("dateTime")
    return {
        "source_id": raw["id"],
        "etag": raw.get("@odata.etag"),
        "item_type": "task",
        "item_timestamp": due or raw.get("lastModifiedDateTime"),
        "title": title,
        "text": _join(title, body),
        "raw": {
            "title": title,
            "body": body,
            "status": status,
            "is_completed": status == "completed",
            "due": due,
            "list_id": raw.get("_list_id"),
        },
    }


def normalize_page(raw: dict) -> dict | None:
    if not isinstance(raw, dict) or not raw.get("id"):
        return None
    title = raw.get("title") or "(untitled page)"
    web_url = ((raw.get("links") or {}).get("oneNoteWebUrl") or {}).get("href")
    return {
        "source_id": raw["id"],
        "etag": raw.get("@odata.etag"),
        "item_type": "note",
        "item_timestamp": raw.get("lastModifiedDateTime"),
        "title": title,
        # Page body requires a separate content GET; embed the title for now.
        "text": title,
        "raw": {
            "title": title,
            "web_url": web_url,
            "last_modified": raw.get("lastModifiedDateTime"),
        },
    }
