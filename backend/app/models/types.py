"""Shared utilities for models."""
from __future__ import annotations

from datetime import datetime, timezone


def utcnow() -> datetime:
    """Timezone-aware current UTC time, used for model defaults."""
    return datetime.now(timezone.utc)
