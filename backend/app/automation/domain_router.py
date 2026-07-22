"""Domain-priority classifier for the tool router.

The tool a message maps to is decided in :func:`collect_service._detect_tool`.
Historically the calendar classifier ran first, so a broad calendar rule
("delete <x>", a bare time cue) could steal a message that clearly belongs to
Contacts or Email ("delete the Rizwan **contact**"). This module fixes that by
naming the message's *domain* first, so routing respects an explicit hierarchy:

    Contacts  (contact / address book / "<name>'s number|email")
    Email     (send/compose mail, inbox, unread, "my emails")
    Calendar / Tasks / …  — everything else, handled by the existing pipeline

Only Contacts and Email are claimed here (they were the ones being stolen); a
``None`` result means "no strong Contacts/Email signal — let the existing
calendar/task/keyword routing decide", so calendar and task behaviour is
unchanged. This is a priority layer, not a full re-implementation of routing.

Deterministic and dependency-light; never raises.
"""
from __future__ import annotations

import re

from app.automation import calendar_flow

CONTACTS = "contacts"
EMAIL = "email"

# --- Contacts signals -------------------------------------------------------
# An explicit contacts noun. "contact" as a noun ("the Rizwan contact", "my
# contacts", "add a contact") — NOT the verb "contact John" (reach out), which
# has no following noun and is left to the existing pipeline.
_CONTACT_NOUN_RE = re.compile(r"\bcontacts?\b|\baddress\s*book\b", re.I)
# A personal-detail lookup without the word "contact": "<name>'s number/phone/
# email", "phone/email/number of|for <name>", "phone number". These are about a
# person's address-book details, so they belong to Contacts.
_CONTACT_LOOKUP_RE = re.compile(
    r"\b(?:'s|s')\s+(?:phone|mobile|cell|number|email|e-?mail|contact\s+details?)\b"
    r"|\b(?:phone|mobile|cell|contact)?\s*number\s+(?:of|for)\b"
    r"|\b(?:phone|mobile|cell)\s+number\b"
    r"|\b(?:email|e-?mail)\s+(?:address\s+)?(?:of|for)\b"
    r"|\b(?:look\s*up|find|search(?:\s+for)?|dial|call|text)\b[^\d@]*\d[\d\s\-().]{5,}",
    re.I,
)
# Editing a person's stored detail — "update Sara's email", "change the mobile
# number" — is a Contacts write, not a mail action. Singular field words only, so
# "update me on my emails" (a mail listing) is NOT caught.
_CONTACT_EDIT_RE = re.compile(
    r"\b(?:update|change|edit|modify|correct|fix|set|rename)\b.{0,40}?"
    r"\b(?:e-?mail|phone|mobile|cell|number)\b",
    re.I,
)

# --- Email signals ----------------------------------------------------------
_SEND_RE = re.compile(r"\b(send|compose|draft|reply|forward)\b", re.I)
_MAIL_NOUN_RE = re.compile(r"\b(e-?mails?|mail|inbox|mailbox|gmail)\b", re.I)
# The message leads with mail-as-a-verb: "email Bob …", "mail the report to …".
_LEADING_MAIL_VERB_RE = re.compile(r"^\s*(?:please\s+|can you\s+|could you\s+)?(?:e-?mail|mail)\s+\S", re.I)
# A mail READ noun that names the mailbox itself.
_MAIL_READ_RE = re.compile(r"\b(inbox|unread|mailbox|gmail|e-?mails?|my\s+mail)\b", re.I)


def is_contacts(message: str) -> bool:
    low = message or ""
    return bool(_CONTACT_NOUN_RE.search(low) or _CONTACT_LOOKUP_RE.search(low)
                or _CONTACT_EDIT_RE.search(low))


def classify(message: str) -> str | None:
    """The message's domain when it clearly belongs to Contacts or Email, else
    ``None`` (defer to the existing calendar/task/keyword routing)."""
    low = message or ""
    if not low.strip():
        return None

    # 1. Contacts win outright — a contacts noun / personal-detail lookup must
    #    never be routed to the calendar (the "delete the Rizwan contact" bug).
    if is_contacts(low):
        return CONTACTS

    # 2. An explicit mail SEND (or mail-as-verb) beats a "reminder" cue, so
    #    "email Bob a reminder about X" is an email, not a calendar reminder.
    if (_SEND_RE.search(low) and _MAIL_NOUN_RE.search(low)) or _LEADING_MAIL_VERB_RE.match(low):
        return EMAIL

    # 3. A genuine "remind me …" is a calendar reminder — defer so the existing
    #    pipeline builds it (protects "remind me to check my mail").
    if calendar_flow.is_reminder_request(low):
        return None

    # 4. A mail read/mailbox reference → Email.
    if _MAIL_READ_RE.search(low):
        return EMAIL

    return None
