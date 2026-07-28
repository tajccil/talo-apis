"""Domain-priority classifier for the tool router.

The tool a message maps to is decided in :func:`collect_service._detect_tool`.
Historically the calendar classifier ran first, so a broad calendar rule
("delete <x>", a bare time cue) could steal a message that clearly belongs to
Contacts or Email ("delete the Rizwan **contact**"). This module fixes that by
naming the message's *domain* first, so routing respects an explicit hierarchy:

    Tasks     (add/create/new/make a task — never Contacts)
    Contacts  (contact / address book / "<name>'s number|email")
    Email     (send/compose mail, inbox, unread, "my emails")
    Calendar / …  — everything else, handled by the existing pipeline

A ``None`` result means "no strong domain signal — let the existing
calendar/task/keyword routing decide". Deterministic and dependency-light;
never raises.
"""
from __future__ import annotations

import re

from app.automation import calendar_flow

TASKS = "tasks"
CONTACTS = "contacts"
EMAIL = "email"

# --- Tasks signals ----------------------------------------------------------
# Explicit task create/list cues. Must beat Contacts: "add a new task" must
# never be read as a people/contact action.
_TASK_CREATE_RE = re.compile(
    r"\b(?:add|create|new|make|start)\b.{0,24}\b(?:a\s+|an\s+|my\s+|new\s+)*"
    r"(?:tasks?|to-?dos?)\b"
    r"|\b(?:tasks?|to-?dos?)\b.{0,16}\b(?:called|named|titled)\b",
    re.I,
)
_TASK_NOUN_ACTION_RE = re.compile(
    r"\b(?:list|show|complete|finish|delete|remove|update|edit|rename|mark|tick)\b"
    r".{0,24}\b(?:tasks?|to-?dos?)\b"
    r"|\b(?:my|the)\s+(?:tasks?|to-?dos?)\b"
    # Bulk complete without repeating "task" ("mark everything as done") still
    # belongs to Tasks when the verb+quantifier pattern is unambiguous.
    r"|\b(?:mark|set|tick)\s+(?:(?:them|they|those|these)\s+)?(?:all|everything)\s+"
    r"(?:as\s+)?(?:done|complete|completed|finished)\b"
    r"|\b(?:complete|finish)\s+(?:(?:them|they|those|these)\s+)?(?:all|everything)\b",
    re.I,
)
# Inventory / count asks and workload idioms. Must beat calendar "today" cues
# so "how many tasks … on table today" never becomes list_events. Kept
# ask-shaped so "email Bob about the task" / "meeting about tasks" stay out.
_TASK_LIST_ASK_RE = re.compile(
    r"\b(?:how\s+many|count|number\s+of|list|show|what|which|any|pending|"
    r"incomplete|open)\b.{0,48}\b(?:tasks?|to-?dos?)\b"
    r"|\b(?:tasks?|to-?dos?)\b.{0,48}\b(?:do\s+i\s+have|i\s+have|have\s+i|"
    r"today|tomorrow|tonight|pending|incomplete|not\s+done|due)\b"
    r"|\bon\s+(?:my|the)\s+(?:table|plate)\b",
    re.I,
)
# Correction after a wrong calendar reply: "these are events — asking about tasks".
_TASK_CORRECTION_RE = re.compile(
    r"\b(?:asking\s+about|i\s+(?:meant|mean)|meant|mean)\s+(?:tasks?|to-?dos?)\b"
    r"|\b(?:these|those)\s+are\s+events?\b.{0,60}\b(?:tasks?|to-?dos?)\b"
    r"|\bnot\s+(?:events?|meetings?|calendar)\b.{0,40}\b(?:tasks?|to-?dos?)\b",
    re.I,
)

# --- Contacts signals -------------------------------------------------------
# An explicit contacts noun. "contact" as a noun ("the Rizwan contact", "my
# contacts", "add a contact") — NOT the verb "contact John" (reach out), which
# has no following noun and is left to the existing pipeline.
_CONTACT_NOUN_RE = re.compile(r"\bcontacts?\b|\baddress\s*book\b", re.I)

# Tokens that are never the left-hand side of "<name> email/phone".
_NOT_A_PERSON = (
    r"a|an|the|my|your|his|her|their|our|this|that|these|those|any|some|more|new|"
    r"send|compose|draft|reply|forward|check|read|open|show|list|get|find|"
    r"search|write|email|mail|e-mail|please|can|could|would|explain|summarize|"
    r"summarise|body|content|contents|latest|newest|oldest|unread|recent|"
    r"starred|important|inbox|message|messages|what|which|who|how|tell|"
    r"give|need|want|have|has|had|do|does|did|is|are|was|were|task|tasks|todo"
)

# A personal-detail lookup without the word "contact".
_CONTACT_LOOKUP_RE = re.compile(
    r"\b(?:'s|s')\s+(?:phone|mobile|cell|number|e-?mail|mail\s*id|email\s+address|"
    r"contact\s+details?)\b"
    r"|\b(?:phone|mobile|cell|contact)?\s*number\s+(?:of|for)\b"
    r"|\b(?:phone|mobile|cell)\s+numbers?\b"
    r"|\b(?:e-?mail|mail\s*id|email\s+address)\s+(?:of|for)\b"
    r"|\b(?:tell\s+me|what(?:'?s|\s+is)|show\s+me|get|give\s+me)\b.{0,40}?"
    r"\b(?:phone|mobile|cell|number|e-?mail|mail\s*id|email\s+address|"
    r"contact\s+details?)\b"
    rf"|\b(?!(?:{_NOT_A_PERSON})\b)[A-Za-z][A-Za-z.'\-]*\b"
    r"\s+(?:phone|mobile|cell|number|mail\s*id|email\s+address)\b"
    rf"|\b(?!(?:{_NOT_A_PERSON})\b)[A-Za-z][A-Za-z.'\-]*\b"
    r"\s+(?:e-?mail|mail)\b(?!\s+(?:from|about|regarding|that|which|i\b|you\b|to\b))"
    r"|\b(?:look\s*up|find|search(?:\s+for)?|dial|call|text)\b[^\d@]*\d[\d\s\-().]{5,}"
    # Reverse phone lookup / identify-this-number (with or without digits yet).
    r"|\bwhose\s+(?:number|contact|phone|mobile)(?:\s+is\s+this)?\b"
    r"|\bwho(?:se)?\s+owns\b.{0,40}\b(?:number|phone|this)?\b"
    r"|\bwho\s+owns\s+\+?\d"
    r"|\bidentify\s+this\s+(?:number|phone|contact)\b"
    r"|\btell\s+me\s+whose\s+contact\b"
    r"|\b(?:find|search)\s+(?:contact|number)\b"
    r"|\bsearch\s+number\b",
    re.I,
)
_BARE_PHONE_RE = re.compile(r"^\s*\+?\d[\d\s\-().]{5,}\d\s*[.!?]*\s*$")
_REVERSE_PHONE_ASK_RE = re.compile(
    r"\bwhose\s+(?:number|contact|phone|mobile)(?:\s+is\s+(?:this|that))?\b"
    r"|\bwho(?:se)?\s+owns\s+this\s+(?:number|phone|contact)?\b"
    r"|\bidentify\s+this\s+(?:number|phone|contact)\b"
    r"|\bwhose\s+contact\s+is\s+this\b",
    re.I,
)
# Editing a person's stored detail. Requires a field word so "add a task" never
# matches.
_CONTACT_EDIT_RE = re.compile(
    r"\b(?:update|change|edit|modify|correct|fix|set|rename|add)\b.{0,40}?"
    r"\b(?:e-?mail|phone|mobile|cell|number)\b",
    re.I,
)
_CONTACT_FIELD_LIST_RE = re.compile(
    r"\b(?:need|want|show|list|get|give\s+me)\b.{0,40}\b(?:mobile|phone|cell)\s*numbers?\b"
    r"|\b(?:mobile|phone|cell)\s+numbers?\b",
    re.I,
)

# --- Email signals ----------------------------------------------------------
_MAIL_WORD = r"(?:e-mails?|emails?|mails)"
_SEND_RE = re.compile(r"\b(send|compose|draft|reply|forward)\b", re.I)
_MAIL_NOUN_RE = re.compile(rf"\b({_MAIL_WORD}|e-?mail|mail|inbox|mailbox|gmail)\b", re.I)
_LEADING_MAIL_VERB_RE = re.compile(
    r"^\s*(?:please\s+|can you\s+|could you\s+)?(?:e-?mail|mail)\s+"
    r"(?!(?:of|for|from|about|regarding|the|my|a|an|to|me)\b)\S",
    re.I,
)
_MAIL_READ_RE = re.compile(
    rf"\b(inbox|unread|mailbox|gmail|mails|e-mails|emails|my\s+(?:e-?)?mails?|"
    r"(?:any|some|new|more)\s+(?:e-?)?mails?|"
    r"not\s+read|not\s+seen|unseen|starred|important|drafts?)\b",
    re.I,
)
_MAILBOX_MESSAGE_RE = re.compile(
    rf"\b(?:latest|newest|oldest|recent|last|first|unread|starred|important)\s+"
    rf"(?:{_MAIL_WORD}|e-?mails?|mail|message)s?\b"
    rf"|\b(?:body|content|contents|subject)\s+of\s+(?:the\s+)?(?:{_MAIL_WORD}|e-?mails?|mail|message)s?\b"
    rf"|\b(?:{_MAIL_WORD}|e-?mails?|mail|message)s?\s+from\b"
    rf"|\b(?:read|explain|summariz(?:e|e)|summarise|open)\b.{{0,40}}?\b(?:{_MAIL_WORD}|e-?mails?|mail|message)s?\b",
    re.I,
)
_EMAIL_ADDR_RE = re.compile(r"\S+@\S+")


def _without_email_addresses(message: str) -> str:
    return _EMAIL_ADDR_RE.sub(" ", message or "")


def is_tasks(message: str) -> bool:
    low = message or ""
    return bool(
        _TASK_CREATE_RE.search(low)
        or _TASK_NOUN_ACTION_RE.search(low)
        or _TASK_LIST_ASK_RE.search(low)
        or _TASK_CORRECTION_RE.search(low)
    )


def is_contacts(message: str) -> bool:
    low = message or ""
    if is_tasks(low):
        return False
    if _BARE_PHONE_RE.match(low):
        return True
    if _REVERSE_PHONE_ASK_RE.search(low):
        return True
    return bool(_CONTACT_NOUN_RE.search(low) or _CONTACT_LOOKUP_RE.search(low)
                or _CONTACT_EDIT_RE.search(low) or _CONTACT_FIELD_LIST_RE.search(low))


def _is_strong_email(message: str, mail_text: str) -> bool:
    return bool(
        (_SEND_RE.search(mail_text) and _MAIL_NOUN_RE.search(mail_text))
        or _LEADING_MAIL_VERB_RE.match(message or "")
        or _MAIL_READ_RE.search(mail_text)
        or _MAILBOX_MESSAGE_RE.search(mail_text)
    )


def classify(message: str) -> str | None:
    """The message's domain when it clearly belongs to Tasks/Contacts/Email, else
    ``None`` (defer to the existing calendar/task/keyword routing)."""
    low = message or ""
    if not low.strip():
        return None

    # 0. Tasks win over Contacts — "add a new task" is never a people lookup.
    if is_tasks(low):
        return TASKS

    mail_text = _without_email_addresses(low)
    strong_email = _is_strong_email(low, mail_text)
    contacts = is_contacts(low)

    if contacts and (_CONTACT_NOUN_RE.search(low) or _CONTACT_EDIT_RE.search(low)
                     or _CONTACT_FIELD_LIST_RE.search(low) or not strong_email):
        return CONTACTS

    if (_SEND_RE.search(mail_text) and _MAIL_NOUN_RE.search(mail_text)) or _LEADING_MAIL_VERB_RE.match(low):
        return EMAIL

    if calendar_flow.is_reminder_request(low):
        return None

    if strong_email:
        return EMAIL

    return None
