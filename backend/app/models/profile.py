"""Household-level profile — one document per user (``user_id`` unique).

Captures the household context every downstream feature personalises against:
the parent's display name, a partner's name if present, and locale/country/
postcode (US-E2-API-2). Nearly every later epic reads this — the Daily Brief
greeting (E3), gift-reminder suggestions (E4), country-specific term/holiday
logic (E8) — so it is the foundational profile record.

Soft-delete via ``deleted_at`` follows the CAT 01 standard used across the
codebase (see :class:`app.models.ios_synced_event.IosSyncedEvent`): a regular
delete stamps ``deleted_at`` and default reads filter it out, while the GDPR
erasure flow (US-E2-API-3) hard-deletes instead.
"""
from __future__ import annotations

from mongoengine import DateTimeField, Document, StringField

from app.models.types import utcnow

# Initial target market is the Edinburgh area, so an unset profile defaults to
# the UK rather than forcing the client to send these on the very first write.
DEFAULT_COUNTRY_CODE = "GB"
DEFAULT_LOCALE = "en-GB"


class Profile(Document):
    meta = {
        "collection": "profiles",
        "indexes": [
            {"fields": ["user_id"], "unique": True},
        ],
    }

    user_id = StringField(required=True, unique=True)
    display_name = StringField(required=True, max_length=255)
    partner_name = StringField(max_length=255)

    # --- Locale (US-E2-API-2) ---
    country_code = StringField(default=DEFAULT_COUNTRY_CODE, max_length=2)
    postcode = StringField(max_length=16)
    locale = StringField(default=DEFAULT_LOCALE, max_length=10)

    created_at = DateTimeField(default=utcnow)
    updated_at = DateTimeField(default=utcnow)
    deleted_at = DateTimeField()

    def to_public_dict(self) -> dict:
        return {
            "id": str(self.id),
            "display_name": self.display_name,
            "partner_name": self.partner_name,
            "country_code": self.country_code,
            "postcode": self.postcode,
            "locale": self.locale,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
