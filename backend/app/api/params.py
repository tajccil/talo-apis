"""Shared query-parameter parsing.

Every list endpoint takes untrusted `?limit=` / `?offset=` values, so parsing
lives here rather than being reinvented per blueprint. Malformed input falls
back to the default instead of raising -- a query string should never produce a
500.
"""
from __future__ import annotations

from flask import request


def int_arg(name: str, default: int, maximum: int, minimum: int = 0) -> int:
    """Parse an int query param, clamped to ``[minimum, maximum]``.

    Missing, blank, or unparseable values yield ``default``. ``minimum`` matters
    for anything passed to a Mongo cursor: ``.limit(0)`` means *unbounded* and a
    negative limit silently truncates, so callers that page results must pass
    ``minimum=1``.
    """
    raw = request.args.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(value, maximum))
