"""Household profile persistence + validation (US-E2-API-1, US-E2-API-2).

One profile per user, keyed by ``user_id``. ``PUT`` is an upsert: ``display_name``
is always required, and the optional fields (partner name, country/locale/
postcode) are applied when present in the payload. Validation runs to completion
BEFORE any write, so an invalid payload is rejected with a structured error and
never leaves a partial save behind (acceptance criterion).
"""
from __future__ import annotations

from mongoengine.errors import NotUniqueError

from app.models.profile import DEFAULT_COUNTRY_CODE, DEFAULT_LOCALE, Profile
from app.models.types import utcnow
from app.services import locale_validation as lv


def get_profile(user) -> Profile | None:
    """The user's live (non-erased) profile, or ``None`` if none saved yet."""
    return Profile.objects(user_id=str(user.id), deleted_at=None).first()


def get_or_default(user) -> dict:
    """Public dict for the profile, or an unsaved default seeded from the user.

    A ``GET`` must be side-effect free, so when no profile exists we return a
    sensible default (display name from the account, GB/en-GB locale) WITHOUT
    persisting it — the client's first ``PUT`` is what creates the row.
    """
    profile = get_profile(user)
    if profile is not None:
        return {**profile.to_public_dict(), "exists": True}
    return {
        "id": None,
        "display_name": user.display_name or "",
        "partner_name": None,
        "country_code": DEFAULT_COUNTRY_CODE,
        "postcode": None,
        "locale": DEFAULT_LOCALE,
        "created_at": None,
        "updated_at": None,
        "exists": False,
    }


def _clean_optional_str(value):
    """A trimmed string, or ``None`` for a blank/absent value (clears the field)."""
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    return trimmed or None


def validate(user, data: dict) -> dict:
    """Return a ``{field: message}`` map of validation errors (empty = valid)."""
    errors: dict[str, str] = {}

    display_name = data.get("display_name")
    if not isinstance(display_name, str) or not display_name.strip():
        errors["display_name"] = "Display name is required."

    if "country_code" in data and data["country_code"] is not None:
        if not lv.is_valid_country_code(data["country_code"]):
            errors["country_code"] = "Must be a valid ISO 3166-1 alpha-2 country code."

    if "locale" in data and data["locale"] is not None:
        if not lv.is_valid_locale(data["locale"]):
            errors["locale"] = "Must be a valid locale like 'en-GB'."

    # Postcode is validated against the country it will be stored under: the new
    # country_code if one is being set (and valid), else the existing/default one.
    if "postcode" in data and _clean_optional_str(data["postcode"]) is not None:
        effective_country = lv.normalize_country_code(data.get("country_code"))
        if effective_country is None or effective_country not in lv.ISO_3166_1_ALPHA2:
            existing = get_profile(user)
            effective_country = (existing.country_code if existing else DEFAULT_COUNTRY_CODE)
        if not lv.is_valid_postcode(effective_country, data["postcode"]):
            errors["postcode"] = "Postcode is not valid for the selected country."

    return errors


def _apply_fields(profile: Profile, data: dict) -> Profile:
    """Apply a validated payload onto a profile instance (no save)."""
    profile.display_name = data["display_name"].strip()
    if "partner_name" in data:
        profile.partner_name = _clean_optional_str(data["partner_name"])
    if "country_code" in data and data["country_code"] is not None:
        profile.country_code = lv.normalize_country_code(data["country_code"])
    if "locale" in data and data["locale"] is not None:
        profile.locale = data["locale"].strip()
    if "postcode" in data:
        profile.postcode = _clean_optional_str(data["postcode"])
    profile.updated_at = utcnow()
    return profile


def upsert_profile(user, data: dict) -> tuple[Profile | None, dict]:
    """Validate then create/update the user's single profile.

    Returns ``(profile, {})`` on success or ``(None, errors)`` when the payload
    fails validation — the caller maps a non-empty error map to a 400.
    """
    errors = validate(user, data)
    if errors:
        return None, errors

    existing = get_profile(user)
    if existing is not None:
        _apply_fields(existing, data).save()
        return existing, {}

    profile = _apply_fields(Profile(user_id=str(user.id)), data)
    try:
        profile.save()
    except NotUniqueError:
        # Lost a concurrent first-write race: another request created the row
        # between our existence check and this save (the user_id unique index
        # is doing its job). Recover by updating the row that won, so a
        # double-submit resolves to a single profile instead of a 500.
        winner = get_profile(user)
        if winner is None:
            raise
        _apply_fields(winner, data).save()
        return winner, {}
    return profile, {}
