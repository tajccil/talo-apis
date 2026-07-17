"""Family-member CRUD (US-E2-API-1).

Every operation is scoped to the owning user (``str(user.id)``) — a member is
fetched by ``(id, user_id)`` so one user can never read or mutate another's
rows. Removal is a soft delete (stamps ``deleted_at``); the default list filters
``deleted_at=None``. Validation runs before any write.
"""
from __future__ import annotations

from datetime import datetime, timezone

from mongoengine.errors import ValidationError

from app.models.family_member import FamilyMember
from app.models.types import utcnow

_MUTABLE_STR_FIELDS = ("name", "relationship", "school")


def _clean_optional_str(value):
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    return trimmed or None


def _parse_date_of_birth(value) -> tuple[datetime | None, str | None]:
    """Parse an ISO ``YYYY-MM-DD`` DOB. Returns ``(datetime, None)`` or
    ``(None, error)``. A blank/absent value is valid and yields ``(None, None)``
    since DOB is optional."""
    if value is None:
        return None, None
    if not isinstance(value, str) or not value.strip():
        return None, None
    try:
        parsed = datetime.strptime(value.strip(), "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None, "date_of_birth must be an ISO date (YYYY-MM-DD)."
    if parsed.date() > utcnow().date():
        return None, "date_of_birth cannot be in the future."
    return parsed, None


def _validate(data: dict, *, require_name: bool) -> dict:
    errors: dict[str, str] = {}
    if require_name or "name" in data:
        if not isinstance(data.get("name"), str) or not data["name"].strip():
            errors["name"] = "Name is required."
    if "date_of_birth" in data:
        _, dob_error = _parse_date_of_birth(data["date_of_birth"])
        if dob_error:
            errors["date_of_birth"] = dob_error
    return errors


def list_members(user) -> list[FamilyMember]:
    return list(
        FamilyMember.objects(user_id=str(user.id), deleted_at=None).order_by("created_at")
    )


def get_member(user, member_id) -> FamilyMember | None:
    """Owned, non-deleted member, or ``None`` (also for a malformed id)."""
    try:
        return FamilyMember.objects(
            id=member_id, user_id=str(user.id), deleted_at=None
        ).first()
    except ValidationError:
        return None


def create_member(user, data: dict) -> tuple[FamilyMember | None, dict]:
    errors = _validate(data, require_name=True)
    if errors:
        return None, errors
    dob, _ = _parse_date_of_birth(data.get("date_of_birth"))
    member = FamilyMember(
        user_id=str(user.id),
        name=data["name"].strip(),
        relationship=(_clean_optional_str(data.get("relationship")) or "child"),
        date_of_birth=dob,
        school=_clean_optional_str(data.get("school")),
    )
    member.save()
    return member, {}


def apply_update(member: FamilyMember, data: dict) -> tuple[FamilyMember | None, dict]:
    """Validate and apply a partial update to an already-fetched member."""
    errors = _validate(data, require_name=False)
    if errors:
        return None, errors
    if "name" in data:
        member.name = data["name"].strip()
    if "relationship" in data:
        member.relationship = _clean_optional_str(data["relationship"]) or "child"
    if "school" in data:
        member.school = _clean_optional_str(data["school"])
    if "date_of_birth" in data:
        member.date_of_birth, _ = _parse_date_of_birth(data["date_of_birth"])
    member.updated_at = utcnow()
    member.save()
    return member, {}


def soft_delete_member(user, member_id) -> bool:
    """Stamp ``deleted_at`` (never a hard delete). Returns ``False`` if not
    found/owned or already deleted."""
    member = get_member(user, member_id)
    if member is None:
        return False
    member.deleted_at = utcnow()
    member.updated_at = utcnow()
    member.save()
    return True
