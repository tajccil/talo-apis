"""Google Contacts connector (People API). Reads are safe; create/update/delete
are writes that require preview + approval.
"""
from __future__ import annotations

from app.integrations.core.base_connector import READ, WRITE, GoogleConnector
from app.integrations.core.permission_policy import IntegrationError

PERSON_FIELDS = "names,nicknames,emailAddresses,phoneNumbers,organizations"

# The primary phone to surface, most-preferred type first (People API `type` is a
# free-form label: "mobile"/"home"/"work"/"main"; iOS-synced contacts use "iPhone").
_PHONE_TYPE_ORDER = ("mobile", "cell", "iphone", "main", "work", "home")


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
    return next((p.get("value") for p in (phones or []) if p.get("value")), None)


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

    def _format(self, person: dict) -> dict:
        names = person.get("names", [])
        nicks = person.get("nicknames", [])
        emails = person.get("emailAddresses", [])
        n0 = names[0] if names else {}
        return {
            "resource_name": person.get("resourceName"),
            "display_name": n0.get("displayName"),
            "given_name": n0.get("givenName"),
            "family_name": n0.get("familyName"),
            "nickname": nicks[0].get("value") if nicks else None,
            "email": emails[0].get("value") if emails else None,
            "emails": [e.get("value") for e in emails if e.get("value")],
            "phone": _pick_phone(person.get("phoneNumbers", [])),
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
            "phone": params.get("phone"),
        }

    def preview_update_contact(self, params: dict) -> dict:
        if not params.get("resource_name"):
            raise IntegrationError("'resource_name' is required.")
        return {"summary": "Update contact", **{k: params.get(k) for k in ("resource_name", "given_name", "email", "phone")}}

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
        if params.get("phone"):
            body["phoneNumbers"] = [{"value": params["phone"]}]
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
        if params.get("phone") is not None:
            body["phoneNumbers"] = [{"value": params["phone"]}]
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
