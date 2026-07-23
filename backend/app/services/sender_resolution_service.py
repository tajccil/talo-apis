"""Read-only, multi-candidate sender lookup for email search ("Taj" -> every
plausible matching sender: display name, alias/nickname, or the local-part of
a known email address).

Deliberately NOT :func:`app.services.entity_resolution_service.resolve_person`
-- that function has the wrong contract for a live search-time lookup: it
creates a new ``Person`` on a weak/no match (a side effect a read-only search
must never have), and on multiple ambiguous name matches it does not return
the list -- it falls through toward creating a duplicate. This module never
writes anything, and always returns every plausible match rather than
collapsing to one or asking which one is meant -- "group multiple matching
senders and search all of them" is the point, not disambiguation.
"""
from __future__ import annotations

import logging
import re
from difflib import SequenceMatcher
from email.utils import parseaddr

from app.integrations.core import permission_policy as pp
from app.models.person import STATUS_ACTIVE, Person

log = logging.getLogger(__name__)

# A live fallback search only ever needs a handful of recent messages to find
# a sender -- this isn't a real mailbox scan, just enough to notice someone
# who emailed but hasn't synced into Person yet.
_LIVE_SEARCH_MAX = 5

# Same threshold entity_resolution_service uses for name-fuzzy matching, so
# "how close is close enough" stays consistent across the codebase.
_FUZZY_THRESHOLD = 0.87
# Attendee suggestions: only auto-phrase "Did you mean X?" at this score.
_HIGH_CONFIDENCE = 0.90
_MAX_ATTENDEE_CANDIDATES = 5
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# Automated / machine senders that must never be offered as an attendee or
# contact (mailer-daemon, no-reply, notification bots, Docs/Meet/Calendar/GitLab/
# Microsoft-security automated addresses, calendar-resource rooms). Matched on the
# email local-part, plus a couple of always-automated domains. Deliberately
# conservative — real people ("support@acme.com" a user actually corresponds with)
# are NOT filtered; only clear machine patterns are.
_AUTOMATED_LOCAL_RE = re.compile(
    r"(?:^|[.\-_+])(?:no-?reply|do-?not-?reply|donotreply|mailer-?daemon|postmaster|"
    r"bounces?|notifications?|notify|alerts?|automated|auto-?confirm|auto-?reply|"
    r"daemon|no-?reply)(?:$|[.\-_+])",
    re.I,
)
_AUTOMATED_DOMAIN_SUBSTR = (
    "resource.calendar.google.com",
    "group.calendar.google.com",
    "googlegroups.com",
    "groups.google.com",
)
# Marketing / list / system senders and calendar group addresses.
_LIST_OR_MARKETING_RE = re.compile(
    r"(?:^|[.\-_+])(?:unsubscribe|newsletter|marketing|promo|promotions?|"
    r"updates?|digest|listserv|mailman)(?:$|[.\-_+])",
    re.I,
)


def _is_automated_address(email: str) -> bool:
    """True for a machine/no-reply/notification address that should never be a
    contact or attendee candidate."""
    email = (email or "").strip().lower()
    if "@" not in email:
        return False
    local, domain = email.split("@", 1)
    if _AUTOMATED_LOCAL_RE.search(local) or _AUTOMATED_LOCAL_RE.search(email):
        return True
    if _LIST_OR_MARKETING_RE.search(email) or _LIST_OR_MARKETING_RE.search(local):
        return True
    return any(d in domain for d in _AUTOMATED_DOMAIN_SUBSTR)


def _drop_automated(rows: list[dict]) -> list[dict]:
    """Filter each candidate's addresses through :func:`_is_automated_address`,
    dropping rows left with no real address."""
    out: list[dict] = []
    for r in rows:
        emails = [e for e in (r.get("emails") or []) if e and not _is_automated_address(e)]
        if emails:
            out.append({**r, "emails": emails})
    return out


def _similarity(a: str, b: str) -> float:
    """Levenshtein-ish ratio via SequenceMatcher (stdlib stand-in for RapidFuzz)."""
    a_n, b_n = _norm(a), _norm(b)
    if not a_n or not b_n:
        return 0.0
    if a_n == b_n:
        return 1.0
    return SequenceMatcher(None, a_n, b_n).ratio()


def _best_score(hint: str, name: str | None, emails: list[str]) -> float:
    """Best similarity of hint vs display name, name tokens, or email local-part."""
    scores = [_similarity(hint, name or "")]
    for tok in _name_tokens(name or ""):
        scores.append(_similarity(hint, tok))
    for email in emails or []:
        scores.append(_similarity(hint, _local_part(email)))
        scores.append(_similarity(hint, email))
    # Substring boosts for partial names ("Shruthi" in "Shruthi Maleyuru").
    nh, nn = _norm(hint), _norm(name or "")
    if nh and nn and (nh in nn or nn in nh):
        scores.append(0.93)
    return max(scores) if scores else 0.0


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip()).casefold()


def _local_part(email: str) -> str:
    """The bit before "@" -- e.g. "taj.shaik" from "taj.shaik@cortexcraft.com"
    -- so a hint like "Taj" can match an address that never appears in any
    Person's display name/aliases yet."""
    return email.split("@", 1)[0] if "@" in email else email


def find_matching_senders(user, hint: str) -> list[dict]:
    """Every Person plausibly matching ``hint`` by display name, alias, or the
    local-part of any known email address.

    Returns ``[{"name": str, "emails": [str, ...]}, ...]`` -- one entry per
    matching Person, each carrying every email address known for them (a
    Person can have more than one). A full email address is returned as its
    own single-candidate match with no DB lookup at all (nothing to resolve).
    Zero Person matches returns ``[]``; the caller
    (``gmail_query.resolve_sender_clause``) falls back to a literal search
    term rather than treating this as an error -- the knowledge base simply
    may not have synced anything from this person yet.
    """
    hint = (hint or "").strip()
    if not hint:
        return []
    if _EMAIL_RE.match(hint):
        return [{"name": hint, "emails": [hint.lower()]}]

    norm_hint = _norm(hint)
    persons = Person.objects(user_id=str(user.id), status=STATUS_ACTIVE)
    matches: list[Person] = []
    for person in persons:
        names = [person.display_name] + list(person.names or [])
        if _matches_hint(norm_hint, names, person.emails or []):
            matches.append(person)

    return [
        {"name": p.display_name, "emails": list(p.emails or [])}
        for p in matches
        if p.emails  # a candidate with no known address is useless for from:
    ]


def _fuzzy_eq(a: str, b: str) -> bool:
    """Two normalized tokens are the "same name" if one contains the other or
    they're within the shared fuzzy threshold — so "Shruthi"/"Sruthi"/"Shruti"
    all match. Empty tokens never match."""
    if not a or not b:
        return False
    if a in b or b in a:
        return True
    return SequenceMatcher(None, a, b).ratio() >= _FUZZY_THRESHOLD


def _name_tokens(text: str) -> list[str]:
    return [t for t in re.split(r"[\s.,_\-]+", _norm(text)) if t]


def _matches_hint(norm_hint: str, names, emails) -> bool:
    """Case-insensitive, partial/fuzzy match of a spoken name against a person's
    display names, aliases, and the local-part of their addresses -- the single
    predicate shared by the Person-DB scan and the live Contacts filter so
    "Harish"/"Hari"/"Haris" all resolve the same way everywhere.

    Fuzzy matching runs against the WHOLE name AND each of its tokens, so a
    spelling variant of a first name still resolves a full "First Last" contact
    ("Sruthi" -> "Shruthi Maleyur"). The hint itself is likewise tokenized so a
    multi-word hint ("Shruthi Maleyur") matches too. The email local-part is
    matched by substring and fuzzy on its tokens.
    """
    hint_tokens = _name_tokens(norm_hint)
    for n in names:
        if not n:
            continue
        whole = _norm(n)
        if norm_hint in whole or whole in norm_hint or _fuzzy_eq(norm_hint, whole):
            return True
        name_toks = _name_tokens(n)
        # Any hint token that fuzzy-matches any name token is a hit ("sruthi" ~
        # "shruthi" inside "Shruthi Maleyur"); a bare hint with no separators is
        # its own single token, so this also covers the common first-name case.
        if any(_fuzzy_eq(ht, nt) for ht in (hint_tokens or [norm_hint]) for nt in name_toks):
            return True
    for e in emails:
        if not e:
            continue
        local = _norm(_local_part(e))
        if norm_hint in local or local in norm_hint:
            return True
        if any(_fuzzy_eq(ht, lt) for ht in (hint_tokens or [norm_hint]) for lt in _name_tokens(local)):
            return True
    return False


def resolve_person_candidates(user, hint: str, *, include_contacts: bool = False) -> list[dict]:
    """The full cascade for "who did they mean": synced Person DB first
    (:func:`find_matching_senders`), then -- only if that comes back empty --
    a live Gmail search, then a live Outlook Mail search. Each stage runs
    only when every prior stage found nothing, so someone who's already
    synced into Person never pays for a live API call. Same contract as
    :func:`find_matching_senders` (``[{"name","emails"}]``, never raises,
    never writes) -- this just widens where "found" can come from.

    ``include_contacts`` switches to the RANKED attendee/contact resolver
    (:func:`_resolve_attendee_candidates`): live Google + Outlook Contacts first
    (exact name before partial), then the synced Person DB ordered by origin
    (saved contact > previous calendar attendee > email correspondent), then live
    mail history — automated/no-reply/notification addresses filtered out and
    results deduped by address. Attendee resolution opts in because inviting
    someone should prefer the address book (and a just-created contact, indexed
    live) over a random past sender. Mail search (``include_contacts=False``)
    keeps the original Person-DB-first cascade unchanged, byte-for-byte.
    """
    hint = (hint or "").strip()
    if not hint:
        return []
    if include_contacts:
        return _resolve_attendee_candidates(user, hint)
    candidates = find_matching_senders(user, hint)
    if candidates:
        return candidates
    candidates = _live_search_gmail(user, hint)
    if candidates:
        return candidates
    return _live_search_outlook_mail(user, hint)


# Person origin -> rank (lower = higher confidence). Saved contacts beat previous
# calendar attendees, which beat email correspondents / loose mentions.
_ORIGIN_RANK = {"contact": 0, "calendar": 1, "email": 2, "mention": 3}


def _person_db_ranked(user, hint: str) -> list[dict]:
    """Person-DB matches as ``[{"name","emails","score"}]`` ordered by
    similarity, then origin, then confidence."""
    try:
        from app.models.person import STATUS_ACTIVE, Person
        matched = []
        for p in Person.objects(user_id=str(user.id), status=STATUS_ACTIVE):
            names = [p.display_name] + list(p.names or [])
            emails = list(p.emails or [])
            if not emails or not _matches_hint(_norm(hint), names, emails):
                continue
            score = max(
                (_best_score(hint, n, emails) for n in names if n),
                default=0.0,
            )
            if any(_norm(n) == _norm(hint) for n in names if n):
                score = 1.0
            rank = _ORIGIN_RANK.get(p.origin, 3)
            # confidence stands in for interaction frequency when no counter exists.
            matched.append((
                -score, rank, -(p.confidence or 0.0),
                p.display_name, emails, score,
            ))
        matched.sort()
        return [
            {"name": nm, "emails": em, "score": sc}
            for _, _, _, nm, em, sc in matched
        ]
    except Exception:  # noqa: BLE001 — no DB / unexpected shape: use the base scan
        rows = find_matching_senders(user, hint)
        for r in rows:
            r["score"] = _best_score(hint, r.get("name"), r.get("emails") or [])
        rows.sort(key=lambda r: -r.get("score", 0))
        return rows


def _resolve_attendee_candidates(user, hint: str) -> list[dict]:
    """Ranked, filtered resolution for attendee/contact lookup (see
    :func:`resolve_person_candidates`). A bare email hint resolves to itself.

    Order: Google/Outlook Contacts → Person DB → Gmail (from/to/participants)
    → Outlook mail. Results ranked by similarity + contact priority + confidence,
    capped at ``_MAX_ATTENDEE_CANDIDATES``, automated/list/marketing addresses
    dropped.
    """
    if _EMAIL_RE.match(hint):
        return [{"name": hint, "emails": [hint.lower()], "score": 1.0}]

    norm_hint = _norm(hint)
    contacts = _drop_automated(_search_contacts(user, hint))
    for c in contacts:
        c["score"] = _best_score(hint, c.get("name"), c.get("emails") or [])
        c["_origin_rank"] = 0  # live address book
    exact = [c for c in contacts if _norm(c.get("name")) == norm_hint]
    for c in exact:
        c["score"] = max(c.get("score") or 0, 0.99)
    partial = [c for c in contacts if c not in exact]

    ranked: list[dict] = []
    for row in exact + partial:
        ranked.append(row)
    for row in _drop_automated(_person_db_ranked(user, hint)):
        row = dict(row)
        row.setdefault("_origin_rank", 1)
        ranked.append(row)
    for row in _drop_automated(_live_search_gmail(user, hint)):
        row = dict(row)
        row["score"] = _best_score(hint, row.get("name"), row.get("emails") or [])
        row["_origin_rank"] = 2
        ranked.append(row)
    for row in _drop_automated(_live_search_outlook_mail(user, hint)):
        row = dict(row)
        row["score"] = _best_score(hint, row.get("name"), row.get("emails") or [])
        row["_origin_rank"] = 2
        ranked.append(row)

    ranked.sort(
        key=lambda r: (
            -(r.get("score") or 0),
            r.get("_origin_rank", 3),
        ),
    )

    # Dedupe by lowercased address, keeping the highest-ranked occurrence.
    seen: set[str] = set()
    out: list[dict] = []
    for row in ranked:
        fresh = [e for e in (row.get("emails") or []) if e.lower() not in seen]
        if not fresh:
            continue
        seen.update(e.lower() for e in fresh)
        out.append({
            "name": row.get("name") or fresh[0],
            "emails": fresh,
            "score": float(row.get("score") or 0),
        })
        if len(out) >= _MAX_ATTENDEE_CANDIDATES:
            break
    return out


def _search_contacts(user, hint: str) -> list[dict]:
    """Live Google + Outlook Contacts lookup, filtered to rows that genuinely
    match ``hint`` (the connectors' own server-side matching is prefix/partial
    and can over-return) and deduped by address. Normalized to the shared
    ``[{"name","emails":[...]}]`` shape."""
    rows = _search_google_contacts(user, hint) + _search_outlook_contacts(user, hint)
    norm_hint = _norm(hint)
    kept: list[dict] = []
    seen: set[str] = set()
    for row in rows:
        emails = [e.lower() for e in (row.get("emails") or []) if e]
        if not emails:
            continue
        # Only surface real matches -- the user was explicit: don't invent or
        # show unrelated contacts. Reuse the exact Person-DB predicate.
        if not _matches_hint(norm_hint, [row.get("name")], emails):
            continue
        fresh = [e for e in emails if e not in seen]
        if not fresh:
            continue
        seen.update(fresh)
        kept.append({"name": row.get("name") or fresh[0], "emails": fresh})
    return kept


def _search_google_contacts(user, hint: str) -> list[dict]:
    if not pp.has_service(user, "contacts"):
        return []
    try:
        from app.integrations.google.contacts_connector import ContactsConnector
        result = ContactsConnector(user).execute_read_action(
            "search_contacts", {"query": hint, "max_results": 15},
        )
    except Exception as exc:  # noqa: BLE001 -- a live contacts lookup is best-effort
        log.warning("sender_resolution: Google contacts search failed for %r: %s", hint, exc)
        return []
    out = []
    for c in (result or {}).get("contacts") or []:
        email = c.get("email")  # google _format returns a single primary address
        if email:
            out.append({"name": c.get("display_name"), "emails": [email]})
    return out


def _search_outlook_contacts(user, hint: str) -> list[dict]:
    if not pp.has_service(user, "outlook_contacts"):
        return []
    try:
        from app.integrations.microsoft.outlook_contacts_connector import OutlookContactsConnector
        result = OutlookContactsConnector(user).execute_read_action(
            "search_contacts", {"query": hint, "max_results": 15},
        )
    except Exception as exc:  # noqa: BLE001 -- a live contacts lookup is best-effort
        log.warning("sender_resolution: Outlook contacts search failed for %r: %s", hint, exc)
        return []
    out = []
    for c in (result or {}).get("contacts") or []:
        emails = [e for e in (c.get("emails") or []) if e]  # outlook normalize: list
        if emails:
            out.append({"name": c.get("name"), "emails": emails})
    return out


def _parse_gmail_from(raw: str | None) -> tuple[str, str] | None:
    """Gmail's raw "From" header ("Taj Shaik <taj.shaik@x.com>") -> (name,
    lowercased address), or None when it carries no usable address. Mirrors
    ``sync_normalizers.py``'s own use of ``parseaddr`` for exactly this."""
    if not raw:
        return None
    name, addr = parseaddr(raw)
    addr = (addr or "").strip().lower()
    if not addr or "@" not in addr:
        return None
    return (name or _local_part(addr), addr)


def _live_search_gmail(user, hint: str) -> list[dict]:
    """Live Gmail search across senders, recipients, and display-name hits.

    Uses ``from:`` / ``to:`` / free-text so thread participants and people the
    user emailed are found, not only inbound From: headers.
    """
    if not pp.has_service(user, "gmail"):
        return []
    try:
        from app.integrations.google.gmail_connector import GmailConnector
        connector = GmailConnector(user)
        queries = (
            f'from:"{hint}"',
            f'to:"{hint}"',
            f'"{hint}"',
        )
        seen: dict[str, str] = {}
        for q in queries:
            try:
                result = connector.execute_read_action(
                    "search_messages", {"query": q, "max_results": _LIVE_SEARCH_MAX},
                )
            except Exception:  # noqa: BLE001
                continue
            for m in (result or {}).get("messages") or []:
                for raw in (
                    m.get("from"),
                    m.get("to"),
                    m.get("cc"),
                    *(m.get("participants") or []),
                ):
                    if isinstance(raw, list):
                        values = raw
                    else:
                        values = [raw] if raw else []
                    for item in values:
                        if isinstance(item, dict):
                            pair = _parse_gmail_from(
                                item.get("email") or item.get("address")
                                or f"{item.get('name') or ''} <{item.get('email') or ''}>"
                            )
                        else:
                            pair = _parse_gmail_from(item if isinstance(item, str) else None)
                        if not pair:
                            continue
                        name, email = pair
                        if _is_automated_address(email):
                            continue
                        # Keep only addresses that actually match the hint.
                        if not _matches_hint(_norm(hint), [name], [email]):
                            continue
                        seen.setdefault(email, name)
        return [{"name": name, "emails": [email]} for email, name in seen.items()]
    except Exception as exc:  # noqa: BLE001 -- a live fallback is best-effort
        log.warning("sender_resolution: live Gmail search failed for %r: %s", hint, exc)
        return []


def _live_search_outlook_mail(user, hint: str) -> list[dict]:
    """A live Outlook Mail search. Unlike Gmail's ``from:`` operator, Graph's
    ``$search`` on ``/me/messages`` is free-text (subject/body/sender), not
    sender-scoped -- so the bare hint is searched, then results are filtered
    down to messages whose sender actually matches the hint (same substring
    check :func:`find_matching_senders` uses) rather than trusting Graph to
    have scoped the search to the sender field. Without this filter, a
    message that merely *mentions* the hint in its body would look like a
    confirmed sender match."""
    if not pp.has_service(user, "outlook_mail"):
        return []
    try:
        from app.integrations.microsoft.outlook_mail_connector import OutlookMailConnector
        result = OutlookMailConnector(user).execute_read_action(
            "search_messages", {"query": hint, "max_results": _LIVE_SEARCH_MAX},
        )
    except Exception as exc:  # noqa: BLE001 -- a live fallback is best-effort
        log.warning("sender_resolution: live Outlook Mail search failed for %r: %s", hint, exc)
        return []

    norm_hint = _norm(hint)
    seen: dict[str, str] = {}
    for m in (result or {}).get("messages") or []:
        email = (m.get("from") or "").strip().lower()
        if not email or "@" not in email:
            continue
        name = m.get("from_name") or ""
        if norm_hint in _norm(name) or norm_hint in _norm(_local_part(email)):
            seen.setdefault(email, name or _local_part(email))
    return [{"name": name, "emails": [email]} for email, name in seen.items()]
