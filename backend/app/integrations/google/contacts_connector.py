"""Google Contacts connector (People API). Reads are safe; create/update/delete
are writes that require preview + approval.
"""
from __future__ import annotations

import logging

from app.integrations.core.base_connector import READ, WRITE, GoogleConnector
from app.integrations.core.permission_policy import IntegrationError

log = logging.getLogger(__name__)

PERSON_FIELDS = "names,nicknames,emailAddresses,phoneNumbers,organizations"

# The primary phone to surface, most-preferred type first (People API `type` is a
# free-form label: "mobile"/"home"/"work"/"main"; iOS-synced contacts use "iPhone").
_PHONE_TYPE_ORDER = ("mobile", "cell", "iphone", "main", "work", "home")


def _phone_values(phones: list[dict]) -> list[str]:
    """Every non-empty phone value from a People API ``phoneNumbers`` list."""
    out: list[str] = []
    seen: set[str] = set()
    for p in phones or []:
        value = (p.get("value") or "").strip()
        if not value or value in seen:
            continue
        seen.add(value)
        out.append(value)
    return out


def _pick_phone(phones: list[dict]) -> str | None:
    """The best phone number for a contact, by type preference, else the first."""
    by_type: dict[str, str] = {}
    for p in phones or []:
        value = (p.get("value") or "").strip()
        if not value:
            continue
        by_type.setdefault((p.get("type") or "").strip().lower(), value)
    for t in _PHONE_TYPE_ORDER:
        if by_type.get(t):
            return by_type[t]
    values = _phone_values(phones)
    return values[0] if values else None


def _param_phone(params: dict) -> str | None:
    """Accept ``phone`` or ``mobile_phone`` (automation writes use the latter)."""
    if params.get("phone") is not None:
        return params.get("phone")
    if params.get("mobile_phone") is not None:
        return params.get("mobile_phone")
    return None


class ContactsConnector(GoogleConnector):
    key = "contacts"
    label = "Google Contacts"
    service_key = "contacts"
    google_api = "people"
    google_api_version = "v1"

    CAPABILITIES = [
        {"name": "list_contacts", "mode": READ,
         "description": "List the user's contacts.",
         "params": {"max_results": "int <= 50"}},
        {"name": "search_contacts", "mode": READ,
         "description": "Search contacts by name, email, or phone.",
         "params": {"query": "string", "max_results": "int <= 30"}},
        {"name": "create_contact", "mode": WRITE,
         "description": "Create a new contact. Requires approval.",
         "params": {"given_name": "string", "family_name": "string", "email": "string", "phone": "string"}},
        {"name": "update_contact", "mode": WRITE,
         "description": "Update a contact's primary name/email/phone. Requires approval.",
         "params": {"resource_name": "people/...", "given_name": "string", "email": "string", "phone": "string"}},
        {"name": "delete_contact", "mode": WRITE,
         "description": "Delete a contact. Requires approval.",
         "params": {"resource_name": "people/..."}},
    ]

    # Background knowledge sync — People API has no Graph-style delta; we page
    # connections once per tick (content_hash dedup keeps it idempotent).
    SYNC_SOURCES = [
        {
            "resource": "contacts",
            "item_type": "contact",
            "cursor_type": "custom",
            "normalize": "sync_normalize_contact",
            "requires_scope": ["contacts.readonly", "contacts"],
        },
    ]

    def sync_normalize_contact(self, raw: dict) -> dict | None:
        from app.integrations.google import sync_normalizers
        return sync_normalizers.normalize_contact(raw)

    def sync_fetch_page(self, cfg: dict, cursor):
        """Return (people, next_page_token, cursor_kind, done) for knowledge sync."""
        svc = self._service()
        kwargs = {
            "resourceName": "people/me",
            "personFields": PERSON_FIELDS,
            "pageSize": 50,
        }
        if cursor:
            kwargs["pageToken"] = cursor
        resp = svc.people().connections().list(**kwargs).execute()
        people = resp.get("connections") or []
        for person in people:
            phones = _phone_values(person.get("phoneNumbers") or [])
            log.info(
                "contacts.sync.google received resource=%s phones=%d values=%s",
                person.get("resourceName"), len(phones), phones[:5],
            )
        next_token = resp.get("nextPageToken")
        done = not next_token
        return people, next_token, "next", done

    def _format(self, person: dict) -> dict:
        names = person.get("names", [])
        nicks = person.get("nicknames", [])
        emails = person.get("emailAddresses", [])
        phone_list = _phone_values(person.get("phoneNumbers", []))
        primary = _pick_phone(person.get("phoneNumbers", []))
        n0 = names[0] if names else {}
        if phone_list:
            log.info(
                "contacts.format.google resource=%s phones=%s",
                person.get("resourceName"), phone_list[:5],
            )
        return {
            "resource_name": person.get("resourceName"),
            "display_name": n0.get("displayName"),
            "given_name": n0.get("givenName"),
            "family_name": n0.get("familyName"),
            "nickname": nicks[0].get("value") if nicks else None,
            "email": emails[0].get("value") if emails else None,
            "emails": [e.get("value") for e in emails if e.get("value")],
            "phone": primary,
            "phones": phone_list,
        }

    # --- reads ---
    def read_list_contacts(self, params: dict) -> dict:
        max_results = min(int(params.get("max_results", 25) or 25), 50)
        resp = self._service().people().connections().list(
            resourceName="people/me", personFields=PERSON_FIELDS, pageSize=max_results
        ).execute()
        contacts = [self._format(p) for p in resp.get("connections", [])]
        return {"contacts": contacts, "count": len(contacts)}

    def read_search_contacts(self, params: dict) -> dict:
        query = params.get("query", "")
        max_results = min(int(params.get("max_results", 15) or 15), 30)
        resp = self._service().people().searchContacts(
            query=query, readMask=PERSON_FIELDS, pageSize=max_results
        ).execute()
        contacts = [self._format(r["person"]) for r in resp.get("results", []) if r.get("person")]
        return {"query": query, "contacts": contacts, "count": len(contacts)}

    # --- write previews ---
    def preview_create_contact(self, params: dict) -> dict:
        return {
            "summary": "Create a new contact",
            "given_name": params.get("given_name"),
            "family_name": params.get("family_name"),
            "email": params.get("email"),
            "phone": _param_phone(params),
        }

    def preview_update_contact(self, params: dict) -> dict:
        if not params.get("resource_name"):
            raise IntegrationError("'resource_name' is required.")
        return {
            "summary": "Update contact",
            "resource_name": params.get("resource_name"),
            "given_name": params.get("given_name"),
            "email": params.get("email"),
            "phone": _param_phone(params),
        }

    def preview_delete_contact(self, params: dict) -> dict:
        if not params.get("resource_name"):
            raise IntegrationError("'resource_name' is required.")
        return {"summary": "Delete contact", "resource_name": params.get("resource_name"),
                "warning": "Approving permanently deletes this contact."}

    # --- write executes ---
    def execute_create_contact(self, params: dict) -> dict:
        body = {
            "names": [{"givenName": params.get("given_name", ""), "familyName": params.get("family_name", "")}],
        }
        if params.get("email"):
            body["emailAddresses"] = [{"value": params["email"]}]
        phone = _param_phone(params)
        if phone:
            body["phoneNumbers"] = [{"value": phone}]
        person = self._service().people().createContact(body=body).execute()
        return {"status": "created", **self._format(person)}

    def execute_update_contact(self, params: dict) -> dict:
        resource_name = params["resource_name"]
        svc = self._service()
        current = svc.people().get(resourceName=resource_name, personFields=PERSON_FIELDS).execute()
        fields = []
        body = {"etag": current.get("etag")}
        if params.get("given_name") is not None:
            body["names"] = [{"givenName": params.get("given_name", ""), "familyName": params.get("family_name", "")}]
            fields.append("names")
        if params.get("email") is not None:
            body["emailAddresses"] = [{"value": params["email"]}]
            fields.append("emailAddresses")
        phone = _param_phone(params)
        if phone is not None:
            body["phoneNumbers"] = [{"value": phone}]
            fields.append("phoneNumbers")
        if not fields:
            raise IntegrationError("Nothing to update.")
        person = svc.people().updateContact(
            resourceName=resource_name, updatePersonFields=",".join(fields), body=body
        ).execute()
        return {"status": "updated", **self._format(person)}

    def execute_delete_contact(self, params: dict) -> dict:
        self._service().people().deleteContact(resourceName=params["resource_name"]).execute()
        return {"status": "deleted", "resource_name": params["resource_name"]}
