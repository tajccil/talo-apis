"""Term-date extraction & confirm business logic (US-E8-API-1).

Keeps the route layer thin (mirrors family_member_service / voice_service): the
blueprint only validates the request envelope and maps outcomes to HTTP; all the
work — resolving the owner-scoped attachment, calling the extractor, normalising
candidates, validating a confirm payload, and persisting — lives here.

Two guarantees this module upholds:
- **Extraction never persists.** ``extract_candidates`` reads and returns; it
  writes nothing. The only writer is ``replace_term_dates`` (called by /confirm).
- **User isolation.** Attachments and family members are always fetched scoped to
  ``str(user.id)``; a cross-user id resolves to "not found", never another
  household's data.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone

from app.automation import conversation_context, term_date_extractor
from app.models.family_member import TermDate
from app.models.types import utcnow
from app.services import family_member_service

log = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# Date parsing — term dates are in the FUTURE, so (unlike a date of birth) a
# future date is valid here. Kept local rather than reusing the DOB parser,
# which deliberately rejects future dates.
# --------------------------------------------------------------------------- #
def _parse_iso_date(value) -> tuple[datetime | None, str | None]:
    if not isinstance(value, str) or not value.strip():
        return None, "must be an ISO date (YYYY-MM-DD)."
    try:
        parsed = datetime.strptime(value.strip(), "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None, "must be an ISO date (YYYY-MM-DD)."
    return parsed, None


def _clean_label(value):
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    return trimmed or None


# --------------------------------------------------------------------------- #
# Extraction (read-only — never writes)
# --------------------------------------------------------------------------- #
def _read_attachment(user, attachment_id):
    """Owner-scoped attachment for ``attachment_id`` (a valid, owned, existing
    row) or ``None``. Reuses the shared owner-scoped lookup so a cross-user or
    malformed id can never resolve to another user's file."""
    if not isinstance(attachment_id, str) or not attachment_id.strip():
        return None
    found = conversation_context.attachment_objects_by_ids(user, [attachment_id.strip()])
    return found[0] if found else None


def _read_bytes(attachment) -> tuple[bytes, str] | None:
    """Raw bytes + mime for an attachment, or ``None`` if the file is unreadable
    (missing on disk / IO error). A missing file is an extraction failure, not a
    404 — the caller degrades to an empty candidate list + manual entry."""
    path = getattr(attachment, "file_path", None)
    if not path or not os.path.exists(path):
        log.warning("Term-date attachment file missing on disk: %s", path)
        return None
    try:
        with open(path, "rb") as fh:
            return fh.read(), (attachment.content_type or "")
    except OSError as exc:
        log.warning("Could not read term-date attachment file: %s", exc)
        return None


def _normalise_candidate(raw) -> dict | None:
    """A single extracted candidate as ``{label, start_date, end_date}`` (ISO
    strings) or ``None`` when it is malformed. Lenient by design: extraction
    silently DROPS anything it can't resolve rather than guessing (AC: unusable
    extraction → empty candidates, never a fabricated date)."""
    if not isinstance(raw, dict):
        return None
    label = _clean_label(raw.get("label"))
    start, start_err = _parse_iso_date(raw.get("start_date"))
    end, end_err = _parse_iso_date(raw.get("end_date"))
    if not label or start_err or end_err or end < start:
        return None
    return {
        "label": label,
        "start_date": start.date().isoformat(),
        "end_date": end.date().isoformat(),
    }


def extract_candidates(user, config, attachment_id) -> dict | None:
    """Extract term-date candidates from an owned attachment.

    Returns the response payload dict on success — including an empty
    ``candidates`` list when extraction fails or finds nothing usable (the client
    then falls back to manual entry). Returns ``None`` ONLY when the attachment
    id is not a valid, owned, existing attachment (the route maps that to 404).
    Never persists anything.
    """
    attachment = _read_attachment(user, attachment_id)
    if attachment is None:
        return None

    candidates: list[dict] = []
    read = _read_bytes(attachment)
    if read is not None:
        file_bytes, mime = read
        extracted = term_date_extractor.extract_term_dates(config, file_bytes, mime)
        if extracted:
            for raw in extracted.get("candidates") or []:
                clean = _normalise_candidate(raw)
                if clean is not None:
                    candidates.append(clean)

    children = [{"id": str(m.id), "name": m.name} for m in family_member_service.list_members(user)]
    ambiguous = len(children) != 1
    return {
        "candidates": candidates,
        "children": children,
        "ambiguous_child": ambiguous,
        "auto_assigned_family_member_id": children[0]["id"] if not ambiguous else None,
    }


# --------------------------------------------------------------------------- #
# Confirm (the only writer)
# --------------------------------------------------------------------------- #
def validate_term_dates(raw) -> tuple[list[TermDate], dict]:
    """Validate a confirm payload's ``term_dates`` list STRICTLY (the parent is
    confirming, so surface problems rather than silently dropping). Returns
    ``(TermDate objects, errors)``; ``errors`` is empty on success."""
    errors: dict = {}
    if not isinstance(raw, list):
        return [], {"term_dates": "term_dates must be a list."}
    if not raw:
        return [], {"term_dates": "At least one term date is required."}

    cleaned: list[TermDate] = []
    item_errors: list[dict] = []
    for idx, item in enumerate(raw):
        err: dict = {}
        if not isinstance(item, dict):
            item_errors.append({"index": idx, "error": "Each term date must be an object."})
            continue
        label = _clean_label(item.get("label"))
        if not label:
            err["label"] = "label is required."
        start, start_err = _parse_iso_date(item.get("start_date"))
        if start_err:
            err["start_date"] = f"start_date {start_err}"
        end, end_err = _parse_iso_date(item.get("end_date"))
        if end_err:
            err["end_date"] = f"end_date {end_err}"
        if not err and end < start:
            err["end_date"] = "end_date must be on or after start_date."
        if err:
            item_errors.append({"index": idx, **err})
            continue
        cleaned.append(TermDate(label=label, start_date=start, end_date=end))

    if item_errors:
        errors["term_dates"] = item_errors
    return (cleaned if not errors else []), errors


def replace_term_dates(member, term_dates: list[TermDate]):
    """Persist the confirmed set as the member's term dates (REPLACE, so a
    repeated confirm is idempotent — no accumulation/duplication). The ONLY write
    path in this module."""
    member.term_dates = term_dates
    member.updated_at = utcnow()
    member.save()
    return member
