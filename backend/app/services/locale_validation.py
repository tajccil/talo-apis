"""Locale/country/postcode validation for the profile (US-E2-API-2).

Deliberately dependency-free: a static ISO 3166-1 alpha-2 allowlist rather than
a full country-data package, and *loose*, locale-aware postcode checks rather
than an exhaustive per-country regex — the spec only asks that a postcode be
plausible for its country (a UK postcode is shaped differently from a US ZIP),
not that it be verified against a postal database.
"""
from __future__ import annotations

import re

# ISO 3166-1 alpha-2. Membership check means a syntactically valid but
# non-existent code (e.g. "XX") is rejected, per the acceptance criteria.
ISO_3166_1_ALPHA2 = frozenset({
    "AD", "AE", "AF", "AG", "AI", "AL", "AM", "AO", "AQ", "AR", "AS", "AT",
    "AU", "AW", "AX", "AZ", "BA", "BB", "BD", "BE", "BF", "BG", "BH", "BI",
    "BJ", "BL", "BM", "BN", "BO", "BQ", "BR", "BS", "BT", "BV", "BW", "BY",
    "BZ", "CA", "CC", "CD", "CF", "CG", "CH", "CI", "CK", "CL", "CM", "CN",
    "CO", "CR", "CU", "CV", "CW", "CX", "CY", "CZ", "DE", "DJ", "DK", "DM",
    "DO", "DZ", "EC", "EE", "EG", "EH", "ER", "ES", "ET", "FI", "FJ", "FK",
    "FM", "FO", "FR", "GA", "GB", "GD", "GE", "GF", "GG", "GH", "GI", "GL",
    "GM", "GN", "GP", "GQ", "GR", "GS", "GT", "GU", "GW", "GY", "HK", "HM",
    "HN", "HR", "HT", "HU", "ID", "IE", "IL", "IM", "IN", "IO", "IQ", "IR",
    "IS", "IT", "JE", "JM", "JO", "JP", "KE", "KG", "KH", "KI", "KM", "KN",
    "KP", "KR", "KW", "KY", "KZ", "LA", "LB", "LC", "LI", "LK", "LR", "LS",
    "LT", "LU", "LV", "LY", "MA", "MC", "MD", "ME", "MF", "MG", "MH", "MK",
    "ML", "MM", "MN", "MO", "MP", "MQ", "MR", "MS", "MT", "MU", "MV", "MW",
    "MX", "MY", "MZ", "NA", "NC", "NE", "NF", "NG", "NI", "NL", "NO", "NP",
    "NR", "NU", "NZ", "OM", "PA", "PE", "PF", "PG", "PH", "PK", "PL", "PM",
    "PN", "PR", "PS", "PT", "PW", "PY", "QA", "RE", "RO", "RS", "RU", "RW",
    "SA", "SB", "SC", "SD", "SE", "SG", "SH", "SI", "SJ", "SK", "SL", "SM",
    "SN", "SO", "SR", "SS", "ST", "SV", "SX", "SY", "SZ", "TC", "TD", "TF",
    "TG", "TH", "TJ", "TK", "TL", "TM", "TN", "TO", "TR", "TT", "TV", "TW",
    "TZ", "UA", "UG", "UM", "US", "UY", "UZ", "VA", "VC", "VE", "VG", "VI",
    "VN", "VU", "WF", "WS", "YE", "YT", "ZA", "ZM", "ZW",
})

_LOCALE_RE = re.compile(r"^[a-z]{2}(-[A-Z]{2})?$")
# Loose UK postcode shape (covers "EH1 1AA", "SW1A 1AA", "M1 1AE", ...). Space
# optional; case-insensitive. Not a full validator — just a plausibility gate.
_UK_POSTCODE_RE = re.compile(r"^[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}$", re.I)
# Generic fallback for every other country: letters/digits/space/hyphen only.
_GENERIC_POSTCODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 \-]{0,10}$")


def normalize_country_code(value) -> str | None:
    """Uppercased, trimmed country code, or ``None`` if not a usable string."""
    if not isinstance(value, str):
        return None
    trimmed = value.strip().upper()
    return trimmed or None


def is_valid_country_code(value) -> bool:
    code = normalize_country_code(value)
    return code is not None and code in ISO_3166_1_ALPHA2


def is_valid_locale(value) -> bool:
    return isinstance(value, str) and bool(_LOCALE_RE.match(value.strip()))


def is_valid_postcode(country_code: str | None, postcode) -> bool:
    """Loose, locale-aware plausibility check.

    UK gets a shape check; everywhere else accepts a short alphanumeric string.
    An empty/blank postcode is handled by the caller (it is optional), so this
    only judges non-empty values.
    """
    if not isinstance(postcode, str):
        return False
    value = postcode.strip()
    if not value:
        return False
    code = normalize_country_code(country_code)
    if code == "GB":
        return bool(_UK_POSTCODE_RE.match(value))
    return bool(_GENERIC_POSTCODE_RE.match(value))
