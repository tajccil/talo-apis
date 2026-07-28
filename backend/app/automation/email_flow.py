"""Deep, read-only understanding of a Gmail search result, and the
conversation memory that lets a follow-up ("open the latest one", "what are
the notes?", "summarise the attachment") resolve without re-asking which
email is meant.

Two responsibilities, mirroring existing narrow helper modules
(``calendar_flow.py`` for state-carrying, ``knowledge_reply.py`` for
LLM-synthesised answers) rather than growing ``collect_service.py`` further:

1. **Deep read** (:func:`answer_with_content`): once a search finds a message,
   fetch its full body + attachment CONTENT (not just metadata) and answer the
   user's actual question with one Gemini call, instead of a raw list of
   subject lines. Attachments are only ever downloaded/read here, on demand
   for a specific message actually being discussed -- never pre-fetched in
   bulk (see gmail_connector.py's ``get_attachment``).
2. **Conversation memory** (:func:`resolve_referenced_email` and friends): the
   compact ``{message_id, subject, from, date}`` shape of whatever was just
   shown rides along in the client-carried ``state`` dict (the same mechanism
   ``calendar_context`` already uses), so "the latest one" / "that email"
   resolve from it instead of the (read-only) Gmail API being re-queried
   speculatively on every turn.
"""
from __future__ import annotations

import logging
import os
import re

import requests

log = logging.getLogger(__name__)

_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

# Capped low: reading N attachments means N extra Gemini calls plus N Gmail
# attachment downloads for a single turn -- "only read attachments when
# needed" (see the module docstring's performance note) means bounding this,
# not "read everything the email has".
_MAX_ATTACHMENTS_READ = 3

_SYSTEM = (
    "You are a read-only email assistant. You are given one or more emails "
    "(subject, sender, date, body, and any attachment content already "
    "extracted for you) plus the user's question. Answer exactly what they "
    "asked, using the body and attachment content together -- don't just "
    "repeat the subject line back at them. Be concise and specific; quote "
    "relevant details (dates, amounts, names, action items) rather than being "
    "vague. The email(s) below ARE available to you for this turn — never say "
    "you don't have access, that an email isn't available, or that it wasn't "
    "included, when it appears in the provided context. If the user also asks "
    "about a different email you were not given, summarise what you have and "
    "offer to open the other one next. Never suggest sending, replying to, "
    "forwarding, or deleting an email, or adding a contact -- you are strictly "
    "read-only and the user hasn't asked for any of that. Plain conversational "
    "prose, no markdown/JSON/headings."
)

# Hint words for "the email/attachment we were just discussing" style
# follow-ups, and for detecting a fresh message that wants CONTENT (not just a
# list of subjects) in the first place.
_REFERENCE_HINTS = (
    "that email", "that message", "the email", "the message", "this email",
    "the latest one", "the newest one", "the first one", "open it", "open that",
    "the notes", "the attachment", "the pdf", "the document", "the file",
)
_DEEP_READ_CUES = (
    "check", "read", "summar", "what does it say", "what's in", "whats in",
    "tell me about", "notes", "what did", "open", "details", "content",
    "explain", "elaborate", "expand on", "brief me", "give me the gist",
    "what's it about", "whats it about",
)

# A "give me a BATCH of recent mail" broad-listing request -- "the top emails",
# "the latest mails", "show recent emails" -- as opposed to a reference to a
# SINGLE specific item ("the top one", "the latest one", both handled by
# _selected_index below) or a genuine deep-read question about ONE named
# message ("read the latest EMAIL from Taj" -- singular, so not matched here).
# Requires the plural noun specifically (trailing "s" mandatory) so it can
# never swallow a singular deep-read target.
_RECENT_LISTING_RE = re.compile(
    r"\b(?:top|latest|newest|recent)\s+(?:\d+\s+)?(?:e-?mails|mails|messages)\b",
    re.I,
)


def is_recent_listing(message: str) -> bool:
    """True for a plural "top/latest/recent N emails" listing request. Used to
    keep both ``wants_deep_read`` and ``resolve_referenced_email`` from
    treating a fresh request for a BATCH of recent mail as a reference to (or
    deep-read of) a single specific message -- the bug where "read the top
    emails" collapsed to re-reading just the newest remembered email instead
    of listing several."""
    return bool(_RECENT_LISTING_RE.search((message or "").lower()))

# A follow-up that clearly names ANOTHER domain isn't an email reference even if
# it happens to carry a read verb ("read my calendar", "open the meeting"). Note:
# "notes"/"attachment" are deliberately NOT here — "the notes"/"the attachment"
# are valid references to an email's own content (see _REFERENCE_HINTS).
_OTHER_DOMAIN_RE = re.compile(
    r"\b(calendar|event|meeting|appointment|reminder|schedule|task|to-?do|"
    r"weather|forecast|temperature|direction|route)s?\b",
    re.I,
)

# Positional selectors over the remembered result list (newest-first).
_ORDINAL_INDEX = {
    "first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2,
    "fourth": 3, "4th": 3, "fifth": 4, "5th": 4,
}
# Words carried by a reference that add no distinguishing signal — so "the email"
# / "that message" resolve to the newest, but "the invoice email" keys on
# "invoice". Kept small: only pronouns, the mail nouns, and the read verbs.
_REFERENCE_STOPWORDS = {
    "the", "that", "this", "it", "one", "ones", "a", "an", "my", "your", "of",
    "email", "emails", "e-mail", "mail", "message", "messages", "thread",
    "open", "read", "check", "summarise", "summarize", "summary", "explain",
    "show", "me", "what", "does", "say", "says", "said", "is", "in", "about",
    "tell", "give", "please", "and", "to", "from", "latest", "newest", "recent",
    "last", "first", "second", "third", "fourth", "fifth", "oldest", "content",
    "notes", "details", "attachment", "attachments", "pdf", "document", "file",
    "elaborate", "expand", "on", "brief", "gist", "whats", "its", "for", "can",
    "you", "up",
    # Common auxiliary/interrogative fillers — never a distinguishing term, so
    # "what ARE the notes" doesn't treat "are" as a subject/sender keyword and
    # hard-block the match (regression: it must still resolve to the newest).
    "are", "was", "were", "be", "been", "am", "do", "did", "how", "why", "when",
    "who", "which", "there", "here", "want", "need", "get", "got", "see", "look",
    "any", "all", "some", "out", "with", "have", "has", "had", "at", "or",
    # Conversational filler in long follow-ups ("summarize that one as well",
    # "open that email instead of saying it isn't available") — never a
    # subject/sender keyword. Without these, _semantic_match returns False and
    # aborts a bare "that one"/"that email" resolve against the active list.
    "well", "also", "too", "could", "would", "should", "instead", "saying",
    "available", "isnt", "isn", "briefly", "though", "previously", "helpful",
    "thanks", "thank", "just", "still", "again", "thing", "things", "kind",
    "looking", "after", "those", "these", "both", "two", "urgent", "urgency",
    "attention", "explain", "explained", "summary", "summaries",
}


def wants_deep_read(message: str) -> bool:
    """True when the user wants the actual CONTENT of an email (read/check/
    summarise/explain/what does it say/notes), not just a list of subject lines."""
    if is_recent_listing(message):
        # "read the top emails" carries the cue word "read", but plural "top
        # emails" asks for a LIST of several messages, not one message's content.
        return False
    low = (message or "").lower()
    return any(cue in low for cue in _DEEP_READ_CUES)


def _selected_index(low: str, count: int) -> int | None:
    """A positional pick over the (newest-first) results — "the second one", "the
    3rd email", "the last/oldest one" — as a 0-based index, or None."""
    if re.search(r"\b(last|oldest|earliest|bottom)\b", low):
        return count - 1
    if re.search(r"\b(latest|newest|first|most recent|top)\b", low):
        return 0
    for word, idx in _ORDINAL_INDEX.items():
        if re.search(rf"\b{re.escape(word)}\b", low):
            return idx if idx < count else None
    m = re.search(r"\b(?:number\s+|#\s*)?(\d{1,2})(?:st|nd|rd|th)?\b", low)
    if m:
        idx = int(m.group(1)) - 1
        if 0 <= idx < count:
            return idx
    return None


# "Open/summarize THE ONE FROM X" / "the email from X" / "the Rizwan one" —
# a reference to a single already-listed message, not a fresh batch search
# ("emails from X", "unread from X", "check emails from X").
_LISTED_SENDER_REF_RE = re.compile(
    r"\b(?:the|that|this)\s+one\s+from\b"
    r"|\b(?:the|that|this)\s+(?:e-?mail|mail|message)\s+from\b"
    r"|\bthe\s+[a-z][a-z0-9.'\-]*(?:\s+[a-z][a-z0-9.'\-]*){0,3}\s+one\b",
    re.I,
)
_THE_NAME_ONE_RE = re.compile(
    r"\bthe\s+([a-z][a-z0-9.'\-]*(?:\s+[a-z][a-z0-9.'\-]*){0,3})\s+one\b",
    re.I,
)


def _is_listed_item_sender_ref(message: str) -> bool:
    """True when the user is pointing at one remembered row by sender name."""
    return bool(_LISTED_SENDER_REF_RE.search(message or ""))


_INSPECT_VERB_RE = re.compile(
    r"\b(?:open|read|show|check|summar(?:ize|ise)|explain|elaborate)\b",
    re.I,
)


def _last_inspect_clause(message: str) -> str:
    """Text from the last open/read/summarize/… verb to the end.

    Long correction turns name several emails ("you explained the AWS one…
    summarize the Google Cloud one as well"). Matching "the X one" / "from X"
    against the whole utterance lets an already-discussed item steal the
    resolve. The clause after the last inspect verb is the ask that matters.
    """
    text = message or ""
    hits = list(_INSPECT_VERB_RE.finditer(text))
    if not hits:
        return text
    return text[hits[-1].start():]


def _remembered_sender_hint(message: str) -> str | None:
    """Sender name the follow-up points at ("from Sheik Rizwan", "the Rizwan one")."""
    from app.automation import gmail_query  # local: avoid import-order cycle

    hint = gmail_query.extract_sender_hint(message or "")
    if hint:
        return hint
    m = _THE_NAME_ONE_RE.search(message or "")
    if not m:
        return None
    name = m.group(1).strip().lower()
    # Ordinals / stopwords are never a person ("the first one", "the latest one").
    if name in _REFERENCE_STOPWORDS or name in _ORDINAL_INDEX:
        return None
    if any(w in _ORDINAL_INDEX or w in _REFERENCE_STOPWORDS for w in name.split()):
        return None
    return name


def _match_remembered_by_sender(hint: str, results: list[dict]) -> dict | None:
    """Newest remembered result whose ``from`` matches ``hint`` (case-insensitive,
    partial OK — "Rizwan" hits "Sheik Rizwan <…>"). Multiple hits → newest of the
    remembered set (results are newest-first)."""
    hint_low = (hint or "").lower().strip()
    if not hint_low:
        return None
    tokens = [t for t in re.findall(r"[a-z0-9]{2,}", hint_low)]
    for r in results:
        hay = (r.get("from") or "").lower()
        if not hay:
            continue
        if hint_low in hay:
            return r
        if tokens and all(t in hay for t in tokens):
            return r
        # Single-token / surname partial: any hint token of length ≥3 in from.
        if any(len(t) >= 3 and t in hay for t in tokens):
            return r
    return None


def _term_in_hay(term: str, hay: str) -> bool:
    """True when ``term`` appears in ``hay``, with a small stem soften so
    "verification" hits subject "verify your account" (and vice versa)."""
    if term in hay:
        return True
    # Shared prefix ≥5 chars covers verify/verification, confirm/confirmation.
    if len(term) >= 5:
        stem = term[:5]
        if stem in hay:
            return True
        for w in re.findall(r"[a-z0-9]{5,}", hay):
            if w.startswith(stem) or term.startswith(w[:5]):
                return True
    return False


def _semantic_match(low: str, results: list[dict]) -> dict | None | bool:
    """Match a follow-up's distinguishing words ("the Gemini email", "the one from
    Taj", "the invoice") against the remembered results' subject/sender.

    Returns the matching result; ``False`` when the message DID carry a
    distinguishing term but nothing matched (the reference is to something not in
    this list — the caller should NOT silently fall back to the newest); or
    ``None`` when there is no distinguishing term (a bare "it"/"that email").

    When the follow-up names a sender via "from …", prefer ``from`` matches so
    conversational filler ("work", "important") in the same utterance cannot
    steal the hit onto an unrelated subject.
    """
    hint = _remembered_sender_hint(low)
    if hint:
        hit = _match_remembered_by_sender(hint, results)
        if hit:
            return hit
    terms = [w for w in re.findall(r"[a-z0-9]{3,}", low) if w not in _REFERENCE_STOPWORDS]
    if hint:
        # Don't let leftover filler terms from a "from X" phrase force a False
        # (no-match) after the sender itself missed — fall through to bare ref.
        hint_tokens = set(re.findall(r"[a-z0-9]{2,}", hint.lower()))
        terms = [t for t in terms if t not in hint_tokens]
        if not terms:
            return None
    if not terms:
        return None
    for r in results:
        hay = f"{r.get('subject') or ''} {r.get('from') or ''}".lower()
        if any(_term_in_hay(t, hay) for t in terms):
            return r
    return False


def email_context_results(messages: list[dict]) -> list[dict]:
    """The compact, state-carryable shape for a batch of search-result
    messages -- just enough to resolve a later "open the latest one" without
    re-fetching from Gmail. Newest-first, matching the order search/read
    results already arrive in."""
    return [
        {
            "message_id": m.get("id"),
            "thread_id": m.get("thread_id"),
            "subject": m.get("subject"),
            "from": m.get("from"),
            "date": m.get("date"),
        }
        for m in (messages or []) if m.get("id")
    ]


# Gmail operators that only a genuine NEW search would carry — temporal windows,
# read/flag state, labels/folders. A bare from:"..." (sender) or an ("a" OR "b")
# keyword group is deliberately excluded: those are exactly what a follow-up
# reference keys on, so they must NOT force a fresh search. has: is excluded here
# too because build_gmail_query emits has:attachment from the bare word
# "attachment", which also appears in the reference "summarise the attachment" —
# attachments are disambiguated by phrasing via _ATTACHMENT_FILTER_RE below.
_NEW_SEARCH_OPERATOR_RE = re.compile(
    r"\b(?:after|before|newer_than|older_than|is|label|in|category):",
)
# Search-style attachment phrasing ("emails WITH an attachment", "attached")
# signals a new search, whereas "summarise THE attachment" / "the attachments"
# references a specific remembered email's file and must stay a follow-up.
_ATTACHMENT_FILTER_RE = re.compile(
    r"\b(?:with|has|have|having|containing|contains?)\s+(?:an?\s+|some\s+)?attachments?\b"
    r"|\battached\b",
    re.I,
)


def _carries_new_search_filter(message: str) -> bool:
    """True when ``message`` builds a Gmail query with a hard filter (date range,
    unread/starred, a with-attachment filter, label/folder) — i.e. it is a new
    search, not a reference to an already-shown result set."""
    from app.automation import gmail_query  # local: avoids any import-order cycle

    if _NEW_RETRIEVAL_RE.search(message or ""):
        return True
    built = gmail_query.build_gmail_query(message)
    # "in:inbox" is build_gmail_query's EMPTY default (no real filter found) — a
    # bare follow-up like "summarise it" collapses to it, so it must never count
    # as a new search or the follow-up would be wrongly sent to a fresh search.
    if built.strip() == "in:inbox":
        return False
    if _NEW_SEARCH_OPERATOR_RE.search(built):
        return True
    return bool(_ATTACHMENT_FILTER_RE.search(message or ""))


# Analytical intents over an already-retrieved result set (ranking, priority,
# reply-likelihood, set summarisation, urgency, categorisation). These must
# NEVER compile into a fresh Gmail keyword search ("deal", "important",
# "matter", "them", …).
_ANALYTICAL_FOLLOWUP_RE = re.compile(
    r"\b(?:which|what)\b.{0,80}\b(?:"
    r"first|priorit\w*|important|urgent|action(?:able)?|"
    r"reply|response|attention|matter|"
    r"deal\s+with|handle\s+first|read\s+first|"
    r"can\s+wait|should\s+(?:i\s+)?(?:read|deal|handle|open|reply|priorit)"
    r")\b"
    r"|\b(?:priorit(?:ize|ise)|rank|triage)\b"
    r"|\b(?:summar(?:ize|ise))\s+"
    r"(?:them|these|those|briefly|the\s+(?:list|emails?|mails?|ones|results|above))\b"
    r"|\b(?:a\s+)?(?:short|brief)\s+summary\b"
    r"|\b(?:categor(?:y|i[sz]e)|group)\s+"
    r"(?:them|these|those|the\s+(?:list|emails?|mails?|ones))\b"
    r"|\bgroup\s+them\b"
    r"|\bhow\s+urgent\b"
    r"|\bmost\s+important\b"
    r"|\bcan\s+wait\b"
    r"|\bdeal\s+with\s+first\b"
    r"|\bneed(?:s)?\s+(?:a\s+)?(?:reply|response)\b"
    r"|\bneed(?:s)?\s+(?:my\s+)?(?:immediate\s+)?(?:attention|action)\b"
    r"|\bmatter\s+today\b"
    r"|\bemails?\s+that\s+matter\b",
    re.I,
)
# "I meant the emails" / "use the list you showed" — restore active result set;
# never compile "listed"/"showed" into a Gmail keyword search.
# Deliberately excludes open/summarize asks ("open that email instead of saying
# it isn't available") — those must resolve to a row and deep-read, not
# re-summarise the whole list.
_EMAIL_LIST_CORRECTION_RE = re.compile(
    r"\b(?:i\s+)?meant\s+the\s+(?:e-?mails?|mails?|list|ones)\b"
    r"|\b(?:use|from)\s+the\s+list\s+you\s+(?:showed|listed|gave)\b"
    r"|\bthe\s+(?:e-?mails?|mails?|list)\s+you\s+(?:listed|showed|mentioned|gave)\b"
    r"|\b(?:go\s+)?back\s+to\s+the\s+(?:e-?mails?|mails?|list)\b",
    re.I,
)
# In-memory refine of the active list ("only human senders", "ignore CI").
_EMAIL_CACHE_REFINEMENT_RE = re.compile(
    r"\b(?:only|just)\s+show\b"
    r"|\bhuman\s+senders?\b"
    r"|\bignore\b.{0,50}\b(?:ci|notification|linkedin|automated|newsletter|alerts?)\b"
    r"|\bnot\s+(?:the\s+)?(?:automated|notifications?|linkedin|ci)\b"
    r"|\bonly\s+(?:the\s+)?(?:human|personal|work)\b"
    r"|\bwithout\s+(?:the\s+)?(?:automated|notifications?|linkedin|ci)\b",
    re.I,
)
_SHOW_MORE_EMAILS_RE = re.compile(
    r"\bshow\s+(?:me\s+)?more(?:\s+(?:e-?mails?|mails?|results?))?\b"
    r"|\b(?:next|more)\s+(?:page|batch)\b"
    r"|\bload\s+more\b",
    re.I,
)
# "Open/read the second email" / "summarize it" is a single-item reference, not
# set analysis — leave those to resolve_referenced_email.
_SINGLE_ITEM_REF_RE = re.compile(
    r"\b(?:open|read|show|check|summar(?:ize|ise))\s+"
    r"(?:the\s+)?(?:(?:first|second|third|fourth|fifth|\d+(?:st|nd|rd|th)?)\s+)?"
    r"(?:one|email|mail|message)\b"
    r"|\b(?:open|read|summar(?:ize|ise))\s+it\b"
    r"|\bthe\s+one\s+from\b",
    re.I,
)
# Explicit new-retrieval verbs ("search/find emails …") — always a fresh search,
# even when a remembered sender name coincides.
_NEW_RETRIEVAL_RE = re.compile(
    r"\b(?:search|find|look\s+up|look\s+for)\b.{0,40}\b(?:(?:e-?)?mails?|emails?|messages?)\b",
    re.I,
)


def _blocks_cache_followup(message: str) -> bool:
    """Hard new-retrieval criteria — never treat as cache analysis/refine."""
    from app.automation import gmail_query  # local: avoid import-order cycle

    text = (message or "").strip()
    if not text or _NEW_RETRIEVAL_RE.search(text):
        return True
    if gmail_query.extract_sender_hint(text) or gmail_query.extract_implicit_sender(text)[0]:
        # "Open the one from Natalie" is a listed-item sender ref, not a new search.
        if not _is_listed_item_sender_ref(text):
            return True
    if _ATTACHMENT_FILTER_RE.search(text):
        return True
    low = text.lower()
    if re.search(
        r"\b(?:starred|spam|junk|trash|deleted|drafts?|promotions?|in\s+sent|sent\s+emails?)\b",
        low,
    ):
        return True
    if re.search(
        r"\bimportant\s+(?:e-?mails?|mails?|messages?)\b"
        r"|\b(?:e-?mails?|mails?|messages?)\s+(?:that\s+are\s+|marked\s+)?important\b",
        low,
    ):
        return True
    return False


def is_analytical_email_followup(message: str) -> bool:
    """True when the user is analysing an already-listed email set (priority,
    reply-needed, summarise them, urgency, categorise, which can wait) — not
    requesting a new Gmail search and not opening one remembered row.

    Time words in analytical phrasing ("need action today", "matter today")
    must NOT force a fresh search — only hard retrieval criteria (sender,
    folder flag, attachment filter, explicit search/find) do.
    """
    from app.automation import gmail_query  # local: avoid import-order cycle

    text = (message or "").strip()
    if not text:
        return False
    if _SINGLE_ITEM_REF_RE.search(text):
        return False
    if _blocks_cache_followup(text):
        return False
    if gmail_query.is_attention_ask(text):
        return True
    return bool(_ANALYTICAL_FOLLOWUP_RE.search(text))


def is_email_list_correction(message: str) -> bool:
    """True when the user is correcting a misroute back to the listed emails."""
    text = (message or "").strip()
    if not text or _blocks_cache_followup(text):
        return False
    return bool(_EMAIL_LIST_CORRECTION_RE.search(text))


def is_email_cache_refinement(message: str) -> bool:
    """True when the user wants an in-memory filter of the active email list."""
    text = (message or "").strip()
    if not text or _SINGLE_ITEM_REF_RE.search(text):
        return False
    if _blocks_cache_followup(text):
        return False
    return bool(_EMAIL_CACHE_REFINEMENT_RE.search(text))


def is_show_more_emails(message: str) -> bool:
    """True when the user asks to see more of a paginated email listing."""
    text = (message or "").strip()
    if not text or _blocks_cache_followup(text):
        return False
    return bool(_SHOW_MORE_EMAILS_RE.search(text))


def filter_cached_emails(message: str, results: list[dict]) -> tuple[list[dict], str]:
    """In-memory filter of ``results`` for a refinement ask. Returns
    (filtered_rows, filter_label). Never calls Gmail."""
    from app.automation.read_response import classify_automated

    low = (message or "").lower()
    want_human = bool(re.search(r"\bhuman\b|\bpersonal\b|\bwork\b", low))
    want_reply = bool(re.search(r"\breply\b|\bresponse\b|\baction\b", low))
    ignore_auto = bool(re.search(
        r"\bignore\b|\bwithout\b|\bnot\s+(?:the\s+)?(?:automated|notifications?)",
        low,
    )) or want_human or want_reply
    ignore_named = bool(re.search(r"\bci\b|\blinkedin\b|\bnewsletter", low))

    out: list[dict] = []
    for r in results or []:
        label = classify_automated(r)
        if ignore_auto and label is not None:
            continue
        if ignore_named and label is not None:
            continue
        out.append(r)

    if want_reply:
        desc = "needing a reply"
    elif want_human:
        desc = "from human senders"
    elif ignore_named:
        desc = "after ignoring automated notifications"
    else:
        desc = "that filter"
    return out, desc


def pagination_honesty_message(displayed: int, total: int | None) -> str:
    """Honest copy when the user asks for more than the loaded page."""
    if total is not None and total > displayed:
        return (
            f"I've shown {displayed} of {total} matching emails so far "
            f"(a page, not the full set). Analysis of 'these' covers the "
            f"{displayed} displayed — ask me to search again if you need a "
            f"different slice, or say which of these to open."
        )
    return (
        f"I've shown all {displayed} emails currently loaded for this list. "
        f"There isn't another page in memory — start a new search if you need "
        f"a wider set."
    )


def resolve_referenced_email(message: str, email_context: dict | None) -> dict | None:
    """The specific prior result a follow-up like "open the latest one" /
    "summarise the attachment" refers to, or None when there's no active email
    context or the message doesn't look like a reference to one.

    ``email_context`` is ``{"results": [...]}`` as stored server-side on the
    ``Conversation`` document (see collect_service._recall_email_context) --
    not the client-carried ``state`` dict, since a synthesised email answer is
    a terminal ``matched: false`` reply the frontend never round-trips
    ``state`` forward from.
    """
    results = (email_context or {}).get("results") or []
    if not results:
        return None
    low = (message or "").lower().strip()
    # Resolve sender/ordinal/semantic against the last inspect clause so a
    # narrative "you explained the AWS one" cannot steal "summarize that one
    # as well" / "open the Google Cloud verification email".
    focus = _last_inspect_clause(message)
    focus_low = focus.lower().strip()
    # A follow-up that names another domain ("read my calendar") isn't an email
    # reference, even though it carries a read verb — let it route normally.
    if _OTHER_DOMAIN_RE.search(low):
        return None
    # "the top emails"/"the latest mails" is a fresh request for a BATCH of
    # recent mail, not a reference to a single remembered item -- even though
    # the bare word "emails" would otherwise trip `mail_ref` below, and "top"/
    # "latest" would otherwise trip `_selected_index`'s single-item pick.
    # Without this, "read the top emails" after any earlier email search
    # collapsed to re-reading just the newest remembered message.
    if is_recent_listing(message):
        return None
    # "Open/summarize THE ONE FROM X" / "the email from X" / "the Rizwan one" —
    # resolve against remembered rows FIRST. Conversational filler in the
    # same utterance ("sound important") must not compile into is:important and
    # abort memory in favour of an empty "recent from X" search. A named sender
    # that isn't in the remembered set must NOT fall through to "newest" — but
    # a descriptive "the HR one" (subject token, not a person) still matches
    # subject/from before we give up to a fresh search.
    if _is_listed_item_sender_ref(focus):
        hint = _remembered_sender_hint(focus)
        if hint:
            hit = _match_remembered_by_sender(hint, results)
            if hit:
                return hit
            tokens = re.findall(r"[a-z0-9]{2,}", hint.lower())
            for r in results:
                hay = f"{r.get('subject') or ''} {r.get('from') or ''}".lower()
                if tokens and any(t in hay for t in tokens):
                    return r
            return None
    has_reference = any(hint in focus_low for hint in _REFERENCE_HINTS) or any(
        hint in low for hint in _REFERENCE_HINTS
    )
    # Also treat a bare mail-noun reference as a follow-up: "the invoice email",
    # "the one from Taj", "what does the Gemini email say". A distinguishing term
    # that matches nothing still resolves to None below (fresh search), so this
    # broad trigger never mis-answers.
    mail_ref = bool(
        re.search(r"\b(e-?mails?|mails?|messages?|thread)\b", focus_low)
        or re.search(r"\b(the|that|this|first|second|third|fourth|fifth|"
                     r"last|latest|newest|oldest|next)\s+one\b", focus_low)
        or _is_listed_item_sender_ref(focus)
        or _is_listed_item_sender_ref(message)
    )
    if not has_reference and not wants_deep_read(message) and not mail_ref:
        return None
    # A message carrying a genuine NEW-search filter — a date/relative range,
    # unread/starred, has:attachment, a label/folder — is a fresh query, not a
    # reference to the remembered set, even if its sender/keyword coincides with a
    # prior result ("emails from Taj last week", "unread emails from Taj"). Route
    # it to a real search rather than re-reading yesterday's Taj email. Checked
    # BEFORE the ordinal pick because "last WEEK"/"last MONTH" are dates, not
    # positions — the ordinal matcher would otherwise read "last" as "the oldest".
    # A bare keyword group like ("invoice" OR "bill") is NOT a hard filter, so
    # "the invoice email" still resolves as a follow-up via the semantic match.
    if _carries_new_search_filter(message):
        return None
    # A positional pick next ("the second one", "the last email").
    idx = _selected_index(focus_low, len(results))
    if idx is not None:
        return results[idx]
    # Then a content/sender match ("the Gemini email", "the one from Taj").
    # Prefer the inspect-clause match; fall back to the full message so a
    # descriptive name earlier in a correction turn ("Google Cloud verification")
    # still hits when the clause itself is a bare "that one as well".
    match = _semantic_match(focus_low, results)
    if not match:
        full_match = _semantic_match(low, results)
        # Only use the full-message hit when the focus clause had no
        # distinguishing miss (None), not when it explicitly missed (False).
        if match is None and full_match:
            match = full_match
    if match is False:
        # A distinguishing term was given but matches nothing remembered — this
        # refers to an email not in the current list, so don't guess the newest.
        return None
    if match:
        return match
    # A bare reference ("open it", "summarise that email") — the newest result.
    return results[0]


def _connector(user):
    from app.integrations.google.gmail_connector import GmailConnector
    return GmailConnector(user)


def search(user, query: str, max_results: int = 10) -> dict | None:
    """Run a live Gmail search now (not deferred to the client's normal
    /execute round trip) -- so a deep-read turn can search and synthesise an
    answer in one step. None on any failure (not connected, network, etc.) --
    the caller falls back to the normal list-view flow."""
    try:
        return _connector(user).execute_read_action(
            "search_messages", {"query": query, "max_results": max_results},
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("email_flow: search failed: %s", exc)
        return None


def count(user, query: str) -> int | None:
    """True match count for ``query`` (the API's own estimate, not a capped
    listing page — see gmail_connector.read_count_messages). None on any
    failure; the caller falls back to the page length."""
    try:
        result = _connector(user).execute_read_action("count_messages", {"query": query})
        return result.get("count") if isinstance(result, dict) else None
    except Exception as exc:  # noqa: BLE001
        log.warning("email_flow: count failed: %s", exc)
        return None


def _read_attachment_texts(user, message_id: str, attachments: list[dict], config) -> list[str]:
    """Best-effort content summary for up to _MAX_ATTACHMENTS_READ attachments
    -- a failure reading any single one is skipped, never aborts the others."""
    from app.automation import vision

    summaries: list[str] = []
    conn = _connector(user)
    for att in (attachments or [])[:_MAX_ATTACHMENTS_READ]:
        attachment_id = att.get("attachment_id")
        if not attachment_id:
            continue
        downloaded = None
        try:
            downloaded = conn.execute_read_action("get_attachment", {
                "message_id": message_id,
                "attachment_id": attachment_id,
                "filename": att.get("filename"),
                "mime_type": att.get("mime_type"),
            })
            text = vision.read_attachment(
                config, downloaded["file_path"], downloaded["content_type"],
                "Extract and summarise the full content of this file.",
            )
            if text:
                summaries.append(f"Attachment \"{att.get('filename') or 'file'}\":\n{text}")
        except Exception as exc:  # noqa: BLE001 — one bad attachment must not sink the others
            log.warning("email_flow: failed to read attachment %s: %s", attachment_id, exc)
        finally:
            if downloaded and downloaded.get("file_path"):
                try:
                    os.remove(downloaded["file_path"])
                except OSError:
                    pass
    return summaries


def answer_with_content(config, user, question: str, message_id: str) -> str | None:
    """Read one message's full body + attachment content and answer
    ``question`` about it with a single Gemini call. None on any failure (no
    key, message unreadable, network) -- the caller falls back to the plain
    subject-line list a search already produces."""
    if not (config.get("LLM_ASSIST_ENABLED") and config.get("GEMINI_API_KEY")):
        return None
    try:
        full = _connector(user).execute_read_action("read_message", {"message_id": message_id})
    except Exception as exc:  # noqa: BLE001
        log.warning("email_flow: failed to read message %s: %s", message_id, exc)
        return None

    attachment_texts = _read_attachment_texts(user, message_id, full.get("attachments"), config)
    context_lines = [
        f"From: {full.get('from') or 'unknown'}",
        f"Date: {full.get('date') or 'unknown'}",
        f"Subject: {full.get('subject') or '(no subject)'}",
        "",
        full.get("body") or "(no body text)",
    ]
    if attachment_texts:
        context_lines.append("")
        context_lines.extend(attachment_texts)

    api_key = config.get("GEMINI_API_KEY")
    model = config.get("GEMINI_MODEL") or "gemini-2.5-pro"
    timeout = config.get("LLM_TIMEOUT_SECONDS") or 20
    body = {
        "systemInstruction": {"parts": [{"text": _SYSTEM}]},
        "contents": [{
            "role": "user",
            "parts": [
                {"text": "\n".join(context_lines)},
                {"text": f"The user's question: {question}"},
            ],
        }],
        "generationConfig": {"temperature": 0.2},
    }
    try:
        resp = requests.post(_ENDPOINT.format(model=model), params={"key": api_key}, json=body, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 — best-effort; never break the chat turn
        log.warning("email_flow: synthesis request failed: %s", exc)
        return None
    if resp.status_code != 200:
        log.warning("email_flow: synthesis Gemini HTTP %s: %s", resp.status_code, resp.text[:400])
        return None
    try:
        text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
    except Exception as exc:  # noqa: BLE001
        log.warning("email_flow: synthesis returned unparseable output: %s", exc)
        return None
    return (text or "").strip() or None


def body_snippet_for_message(user, message_id: str, *, limit: int = 500) -> str | None:
    """Fetch body text by stable message_id when the cache only has metadata.
    No LLM — for open/inspect fallbacks. None on any failure."""
    if not message_id:
        return None
    try:
        full = _connector(user).execute_read_action("read_message", {"message_id": message_id})
    except Exception as exc:  # noqa: BLE001
        log.warning("email_flow: body snippet failed for %s: %s", message_id, exc)
        return None
    body = (full.get("body") or "").strip()
    if not body:
        return None
    if len(body) > limit:
        return body[:limit].rstrip() + "…"
    return body


def count_reply_text(query: str | None, count: int) -> str:
    """Plain-language answer for a "how many"/"count" question -- phrased
    against what was actually counted (unread vs. the whole inbox vs. a
    filtered query), never a bare number with no context."""
    query = (query or "").strip()
    plural = "" if count == 1 else "s"
    if "is:unread" in query:
        return f"You have {count} unread email{plural}."
    if not query or query == "in:inbox":
        return f"You have {count} email{plural} in your inbox."
    return f'{count} email{plural} matched "{query}".'


def no_match_message(hint: str, candidate_names: list[str] | None = None) -> str:
    """The spec's requested phrasing for a failed sender search -- explains
    WHAT was searched instead of a bare "I couldn't find X"."""
    if candidate_names:
        names = "; ".join(candidate_names)
        return (
            f'I found matching senders for "{hint}" ({names}), but none of them '
            "have any recent emails."
        )
    return (
        f'No emails matched "{hint}". I searched display names, aliases, and '
        "email addresses."
    )


def trim_for_listing(messages: list[dict]) -> list[dict]:
    """``{"from","subject"}`` only -- the "what are my mails" broad-listing
    shape (US: strict from/subject, no id/thread/snippet/date/HTML/body).
    Other Gmail/Outlook Mail intents keep their richer connector shape
    unchanged; this is only applied to the specific broad-listing turn (see
    ``gmail_query.is_broad_mail_listing`` / ``api/automation.py``'s
    ``execute()``)."""
    return [{"from": m.get("from"), "subject": m.get("subject")} for m in (messages or [])]
