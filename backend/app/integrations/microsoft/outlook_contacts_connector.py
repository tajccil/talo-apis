"""Outlook Contacts connector: read (Contacts.Read) and create (Contacts.ReadWrite).

Mirrors the Google Contacts action surface so the automation layer can treat
either provider the same. Reads are direct; creating a contact is a WRITE and
therefore goes through preview + explicit approval like every other write.
"""
from __future__ import annotations

import logging

from app.integrations.core.base_connector import READ, WRITE
from app.integrations.core.permission_policy import IntegrationError
from app.integrations.microsoft.graph_client import clamp_top
from app.integrations.microsoft.outlook_calendar_connector import MicrosoftConnector

log = logging.getLogger(__name__)

_SELECT = ("id,displayName,givenName,surname,nickName,emailAddresses,"
           "mobilePhone,businessPhones,homePhones,companyName")


def _all_phones(contact: dict) -> list[str]:
    """Every phone from mobile / business / home fields (deduped, order preserved)."""
    out: list[str] = []
    seen: set[str] = set()
    mobile = (contact.get("mobilePhone") or "").strip()
    if mobile:
        seen.add(mobile)
        out.append(mobile)
    for key in ("businessPhones", "homePhones"):
        for v in contact.get(key) or []:
            value = (v or "").strip()
            if value and value not in seen:
                seen.add(value)
                out.append(value)
    return out


def _pick_phone(contact: dict) -> str | None:
    """Primary phone, most-preferred first: mobile, then work, then home."""
    phones = _all_phones(contact)
    return phones[0] if phones else None


def _normalize(contact: dict) -> dict:
    emails = [e.get("address") for e in (contact.get("emailAddresses") or []) if e.get("address")]
    phones = _all_phones(contact)
    if phones:
        log.info(
            "contacts.format.outlook id=%s phones=%d values=%s",
            contact.get("id"), len(phones), phones[:5],
        )
    return {
        "id": contact.get("id"),
        "name": contact.get("displayName"),
        "given_name": contact.get("givenName"),
        "surname": contact.get("surname"),
        "nickname": contact.get("nickName"),
        "emails": emails,
        "mobile_phone": contact.get("mobilePhone"),
        "phone": _pick_phone(contact),
        "phones": phones,
        "company": contact.get("companyName"),
        "provider": "microsoft",
    }


class OutlookContactsConnector(MicrosoftConnector):
    key = "outlook_contacts"
    label = "Outlook Contacts"
    service_key = "outlook_contacts"

    CAPABILITIES = [
        {"name": "list_contacts", "mode": READ,
         "description": "List Outlook contacts.",
         "params": {"max_results": "int <= 50"}},
        {"name": "search_contacts", "mode": READ,
         "description": "Search Outlook contacts whose name starts with a term.",
         "params": {"query": "string", "max_results": "int <= 50"}},
        {"name": "read_contact", "mode": READ,
         "description": "Read one Outlook contact by id.",
         "params": {"contact_id": "string"}},
        {"name": "create_contact", "mode": WRITE,
         "description": "Create an Outlook contact. Requires explicit approval.",
         "params": {"given_name": "string", "surname": "string",
                    "email": "string", "mobile_phone": "string"}},
        {"name": "update_contact", "mode": WRITE,
         "description": "Update an Outlook contact's name/email/phone. Requires approval.",
         "params": {"contact_id": "string", "given_name": "string", "surname": "string",
                    "email": "string", "mobile_phone": "string"}},
        {"name": "delete_contact", "mode": WRITE,
         "description": "Delete an Outlook contact. Requires approval.",
         "params": {"contact_id": "string"}},
    ]

    # Background knowledge sync. Contacts are the AUTHORITATIVE seed for the
    # cross-app Person graph — the entity linker upserts a canonical Person per
    # contact (rich name/email/company) so later email/calendar mentions resolve
    # to it by email.
    SYNC_SOURCES = [
        {
            "resource": "contacts",
            "item_type": "contact",
            "cursor_type": "delta",
            "initial_path": "/me/contacts/delta",
            "select": [
                "id", "displayName", "givenName", "surname",
                "emailAddresses", "mobilePhone", "businessPhones", "homePhones",
                "companyName", "jobTitle",
            ],
            "normalize": "sync_normalize_contact",
            "requires_scope": ["Contacts.Read"],
        },
    ]

    def sync_normalize_contact(self, raw: dict) -> dict | None:
        from app.integrations.microsoft import sync_normalizers
        return sync_normalizers.normalize_contact(raw)

    # --- read ---
    def read_list_contacts(self, params: dict) -> dict:
        data = self._graph().get(
            "/me/contacts",
            params={"$select": _SELECT, "$orderby": "displayName",
                    "$top": clamp_top(params.get("max_results"), ceiling=50)},
        )
        contacts = [_normalize(c) for c in data.get("value", [])]
        return {"contacts": contacts, "count": len(contacts)}

    def read_search_contacts(self, params: dict) -> dict:
        query = (params.get("query") or "").strip()
        if not query:
            raise IntegrationError("'query' is required to search contacts.")
        # startswith on displayName is broadly supported and avoids Graph's
        # $search quirks on the contacts collection.
        safe = query.replace("'", "''")
        data = self._graph().get(
            "/me/contacts",
            params={"$select": _SELECT,
                    "$filter": f"startswith(displayName,'{safe}')",
                    "$top": clamp_top(params.get("max_results"), ceiling=50)},
        )
        contacts = [_normalize(c) for c in data.get("value", [])]
        return {"contacts": contacts, "count": len(contacts)}

    def read_read_contact(self, params: dict) -> dict:
        contact_id = params.get("contact_id")
        if not contact_id:
            raise IntegrationError("'contact_id' is required.")
        return _normalize(self._graph().get(f"/me/contacts/{contact_id}", params={"$select": _SELECT}))

    # --- write: preview + execute ---
    def preview_create_contact(self, params: dict) -> dict:
        return {
            "summary": "Create an Outlook contact",
            "given_name": params.get("given_name"),
            "surname": params.get("surname"),
            "email": params.get("email"),
            "mobile_phone": params.get("mobile_phone"),
            "warning": "Approving this will add a real contact to your Outlook address book.",
        }

    def execute_create_contact(self, params: dict) -> dict:
        given = (params.get("given_name") or "").strip()
        surname = (params.get("surname") or "").strip()
        email = (params.get("email") or "").strip()
        if not (given or surname or email):
            raise IntegrationError("A contact needs at least a name or an email address.")
        body: dict = {"givenName": given or None, "surname": surname or None}
        if email:
            body["emailAddresses"] = [{"address": email, "name": (f"{given} {surname}".strip() or email)}]
        phone = (params.get("mobile_phone") or params.get("phone") or "").strip()
        if phone:
            body["mobilePhone"] = phone
        created = self._graph().post("/me/contacts", json=body)
        result = _normalize(created)
        result["_audit"] = {"status": "created", "contact_id": result["id"]}
        return result

    def preview_update_contact(self, params: dict) -> dict:
        if not params.get("contact_id"):
            raise IntegrationError("'contact_id' is required.")
        return {"summary": "Update Outlook contact",
                **{k: params.get(k) for k in ("contact_id", "given_name", "surname", "email", "mobile_phone")},
                "warning": "Approving this will change a real contact in your Outlook address book."}

    def execute_update_contact(self, params: dict) -> dict:
        contact_id = params.get("contact_id")
        if not contact_id:
            raise IntegrationError("'contact_id' is required.")
        body: dict = {}
        if params.get("given_name") is not None:
            body["givenName"] = params.get("given_name") or ""
        if params.get("surname") is not None:
            body["surname"] = params.get("surname") or ""
        if params.get("email"):
            body["emailAddresses"] = [{"address": params["email"]}]
        phone = params.get("mobile_phone") if params.get("mobile_phone") is not None else params.get("phone")
        if phone:
            body["mobilePhone"] = phone
        if not body:
            raise IntegrationError("Nothing to update.")
        updated = self._graph().patch(f"/me/contacts/{contact_id}", json=body)
        result = _normalize(updated)
        result["_audit"] = {"status": "updated", "contact_id": contact_id}
        return result

    def preview_delete_contact(self, params: dict) -> dict:
        if not params.get("contact_id"):
            raise IntegrationError("'contact_id' is required.")
        return {"summary": "Delete Outlook contact", "contact_id": params["contact_id"],
                "warning": "Approving permanently deletes this contact."}

    def execute_delete_contact(self, params: dict) -> dict:
        contact_id = params.get("contact_id")
        if not contact_id:
            raise IntegrationError("'contact_id' is required.")
        self._graph().delete(f"/me/contacts/{contact_id}")
        return {"status": "deleted", "contact_id": contact_id,
                "_audit": {"status": "deleted", "contact_id": contact_id}}
