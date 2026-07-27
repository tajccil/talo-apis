"""The shared reasoning layer.

Everything here answers one question: *what is the user actually doing?* — asked
BEFORE any tool is selected or any slot is filled literally. It is the thin layer
that makes the assistant reason like an LLM while leaving the existing planner,
state machine, slot collection and workflow engine untouched: it only classifies
and normalises; it never routes or executes.

Three concerns live here, both used by the single shared conversation engine
(``collect_service``) so every tool benefits equally (no per-tool follow-up
handling):

1. **Inquiry classification** (:func:`classify_inquiry`) — is a message a question
   about a *connection/integration* ("Do I have Teams calendar?") or the app's
   *capabilities* ("what can you do?"), rather than a request for calendar/email
   data? :func:`answer_connection_inquiry` answers the connection case truthfully
   from ``permission_policy``.

2. **Follow-up interpretation** (:func:`interpret_followup`) — while a workflow is
   awaiting a value, is the latest reply a slot value, a *correction* ("I said
   Jagan"), a selection ("the second one"), a confirmation, a cancellation, or a
   new request? This is what stops a correction being searched/stored literally,
   and it applies to *every* slot, not just attendees.

3. **Conversation decision** (:func:`classify_turn`) — named turn kinds
   (CONTINUE / ANSWER_PENDING / MODIFY_ACTIVE / NEW_REQUEST / CANCEL /
   GENERAL_QUERY / OUT_OF_SCOPE) composed from the helpers above, so every
   message is re-evaluated before routing without replacing the router.

Design contract (mirrors ``llm_extractor``): LLM-first, deterministic fallback.
When Gemini is configured the LLM does the reasoning; otherwise (or on any LLM
failure) a dependency-free rule-based path takes over, so behaviour degrades
gracefully and stays predictable in tests. Nothing here ever raises.
"""
from __future__ import annotations

import re
from datetime import datetime

from app.automation import confirmation, llm_extractor, slot_filler
from app.integrations.core import permission_policy as pp
from app.integrations.core import scope_registry

# --- follow-up verdict kinds ------------------------------------------------
SLOT_VALUE = "slot_value"
CORRECTION = "correction"
CONFIRMATION = "confirmation"
SELECTION = "selection"
CANCELLATION = "cancellation"
NEW_INTENT = "new_intent"
UNCLEAR = "unclear"


# ===========================================================================
# 1. Inquiry classification: connection vs capability vs data
# ===========================================================================

# Words that only appear when someone is asking about a CONNECTION, not data.
_CONNECTION_SIGNAL = re.compile(
    r"\b(connect|connected|connection|linked|link|hooked up|set up|"
    r"integrat\w*|authoris\w*|authoriz\w*|sign(?:ed)? in|logged in|"
    r"have access to|has access to|access to my)\b",
    re.I,
)
# "do I have X" / "have I got X" openers — a connection question ONLY when X is a
# product/integration name and there's no data/time cue (see _DATA_CUE).
_HAVE_OPENER = re.compile(
    r"^\s*(?:do i have|have i got|do i have a|is my|are my|do you have|"
    r"can you (?:access|see|use|reach)|do you support)\b",
    re.I,
)
# Cues that mean "show me data" / "do a thing" — disqualify a connection reading.
_DATA_CUE = re.compile(
    r"\b(today|tomorrow|tonight|this week|next week|yesterday|"
    r"on my|scheduled|coming up|upcoming|any (?:meetings|events|emails|mail|tasks)|"
    r"what'?s on|show|list|read|open|create|add|send|schedule|cancel|delete|"
    r"unread|at \d|\bam\b|\bpm\b)\b",
    re.I,
)
# General "what is connected" phrasings. Deliberately keyed on ACCOUNT /
# INTEGRATION / SERVICE / APP nouns (or a bare "what's connected"), NOT on
# "which calendars" — the latter is a real data tool (calendar_list_calendars,
# listing the user's sub-calendars), so it must never be read as a connection
# question.
_WHAT_CONNECTED = re.compile(
    r"\b(?:what|which|what'?s)\b.{0,40}\b"
    r"(?:account|accounts|integration|integrations|service|services|app|apps)\b"
    r"|\bwhat(?:'?s| is| have i(?:\s+got)?| do i have)\b[^a-z]{0,12}connect",
    re.I,
)

# Product/integration words → the scope_registry service key they refer to.
# Order matters only for readability; matching collects ALL that hit.
_PRODUCT_TO_SERVICE = [
    (re.compile(r"\bteams\b", re.I), "microsoft_teams"),
    (re.compile(r"\bgmail\b", re.I), "gmail"),
    (re.compile(r"\boutlook\s+mail\b", re.I), "outlook_mail"),
    (re.compile(r"\boutlook\s+calendar\b", re.I), "outlook_calendar"),
    (re.compile(r"\bgoogle\s+calendar\b", re.I), "calendar"),
    (re.compile(r"\boutlook\s+contacts?\b", re.I), "outlook_contacts"),
    (re.compile(r"\bgoogle\s+contacts?\b", re.I), "contacts"),
    (re.compile(r"\bonenote\b", re.I), "onenote"),
    (re.compile(r"\b(?:microsoft\s+to[\s-]?do|ms\s+to[\s-]?do)\b", re.I), "microsoft_todo"),
    (re.compile(r"\bgoogle\s+tasks?\b", re.I), "tasks"),
]
# A product word that only names a PROVIDER, not one service — used to widen a
# vague "outlook"/"microsoft"/"google" reference to that provider's services.
_PROVIDER_WORDS = {
    "microsoft": scope_registry.MICROSOFT,
    "outlook": scope_registry.MICROSOFT,
    # "Teams calendar" means the Microsoft (Outlook) calendar — treat Teams as a
    # Microsoft cue so a bare "calendar"/"mail" noun beside it widens correctly.
    "teams": scope_registry.MICROSOFT,
    "google": scope_registry.GOOGLE,
}
# Bare nouns that, combined with a provider/product cue, still point at a service.
_CALENDAR_WORD = re.compile(r"\bcalendar\b", re.I)
_MAIL_WORD = re.compile(r"\b(mail|email|inbox)\b", re.I)


def _has_product_reference(message: str) -> bool:
    low = (message or "").lower()
    if any(rx.search(low) for rx, _ in _PRODUCT_TO_SERVICE):
        return True
    if any(w in low for w in _PROVIDER_WORDS):
        return True
    return False


def _maybe_inquiry(message: str) -> bool:
    """Cheap pre-filter: could this message plausibly be a connection/capability
    question at all? Used to avoid spending an LLM call on the overwhelming
    majority of turns (plain commands and data requests) — the LLM only runs when
    a connection/product signal is actually present."""
    if _WHAT_CONNECTED.search(message):
        return True
    if _has_product_reference(message) and (
        _CONNECTION_SIGNAL.search(message) or _HAVE_OPENER.match(message)
    ):
        return True
    return False


def classify_inquiry(config, message: str, history: str | None = None) -> str | None:
    """``"connection"``, ``"capability"``, or ``None`` (not an inquiry we answer
    specially — let normal routing handle it).

    LLM-first: :func:`llm_extractor.classify_inquiry` decides among
    connection/capability/data/other; we only act on the first two. On any LLM
    failure, fall back to the deterministic rules below. ``"data"``/``"other"``
    map to ``None`` so the message flows on to the existing planner unchanged.
    """
    message = (message or "").strip()
    if not message:
        return None
    # Skip the LLM entirely on messages that carry no connection/product signal —
    # cost control, and it guarantees a plain command is never even considered an
    # inquiry (a data cue always wins in the deterministic path below anyway).
    if not _maybe_inquiry(message):
        return None

    llm_kind = llm_extractor.classify_inquiry(config, message, history=history)
    if llm_kind in ("connection", "capability"):
        return llm_kind
    if llm_kind in ("data", "other"):
        return None  # LLM was confident it is NOT an inquiry we special-case

    # Deterministic fallback (LLM off/unavailable).
    if _DATA_CUE.search(message):
        return None  # a data/action request never becomes a connection question
    if _WHAT_CONNECTED.search(message):
        return "connection"
    if _CONNECTION_SIGNAL.search(message) and _has_product_reference(message):
        return "connection"
    if _HAVE_OPENER.match(message) and _has_product_reference(message):
        return "connection"
    return None


def _services_referenced(message: str) -> list[str]:
    """The scope_registry service keys a connection question is about (possibly
    several: "Teams calendar" names both Teams and the Microsoft calendar). Empty
    means "asking generally about everything connected"."""
    low = (message or "").lower()
    keys: list[str] = []
    for rx, key in _PRODUCT_TO_SERVICE:
        if rx.search(low) and key not in keys:
            keys.append(key)

    # Provider word + a bare noun ("teams calendar", "microsoft mail",
    # "google calendar" already caught above) — widen to the matching service.
    providers = {prov for word, prov in _PROVIDER_WORDS.items() if word in low}
    if _CALENDAR_WORD.search(low):
        if scope_registry.MICROSOFT in providers and "outlook_calendar" not in keys:
            keys.append("outlook_calendar")
        if scope_registry.GOOGLE in providers and "calendar" not in keys:
            keys.append("calendar")
    if _MAIL_WORD.search(low):
        if scope_registry.MICROSOFT in providers and "outlook_mail" not in keys:
            keys.append("outlook_mail")
        if scope_registry.GOOGLE in providers and "gmail" not in keys:
            keys.append("gmail")
    return keys


def _connected_summary(user, config) -> str:
    """A prose list of what IS connected, grouped by provider — the answer to a
    general 'what's connected?'."""
    connected = []
    for svc in scope_registry.list_services():
        if not svc.requires_oauth:
            continue  # API-key services (maps/weather) aren't per-user connections
        if pp.has_service(user, svc.key):
            connected.append(svc.label)
    if connected:
        return "You currently have these connected: " + ", ".join(connected) + "."
    return ("You don't have any accounts connected yet. You can connect Google or "
            "Microsoft services from the Dashboard.")


def answer_connection_inquiry(user, config, message: str) -> str:
    """Answer 'Do I have <X>?' / 'is <X> connected?' truthfully from the live
    connection state — never a guess, never a data lookup."""
    keys = _services_referenced(message)
    if not keys:
        return _connected_summary(user, config)

    parts: list[str] = []
    for key in keys:
        svc = scope_registry.get_service(key)
        if svc is None:
            continue
        if pp.has_service(user, key):
            parts.append(f"Yes — {svc.label} is connected.")
        else:
            parts.append(
                f"No — {svc.label} isn't connected yet. You can connect it from the Dashboard."
            )
    if not parts:
        return _connected_summary(user, config)
    return " ".join(parts)


# ===========================================================================
# 2. Follow-up interpretation (correction / selection / confirmation / ...)
# ===========================================================================

# Conversational framing that precedes a corrected value. A generalisation of
# attendee_resolution._LEADIN_RE to EVERY slot (title, time, location, subject,
# task name, …) — the point of the "works for all slots" requirement.
_CORRECTION_LEADIN = re.compile(
    r"^\s*"
    # An optional bare negation / redirect prefix ("no,", "actually", "rather"),
    # strippable on its own even when no correction verb follows ("no, 3 PM").
    r"(?:(?:no+|nope|nah|not|actually|rather|instead(?:\s+of\s+that)?)\b[\s,:.!-]*)?"
    # An optional correction verb phrase.
    r"(?:(?:i\s+(?:said|meant|mean)|it'?s|its|the\s+name\s+is|name\s+is|"
    r"(?:his|her|their)\s+name\s+is|i\s+wanted?|i'?d\s+like|"
    r"make\s+it|makes\s+it|change\s+it\s+to|change\s+to|set\s+it\s+to)\b[\s,:]*)?",
    re.I,
)
# A leading cue that, on its own, marks the message as a correction even when the
# lead-in regex above didn't strip anything (e.g. "actually, tomorrow").
_CORRECTION_CUE = re.compile(
    r"^\s*(?:no+\b|nope\b|nah\b|actually\b|rather\b|instead\b|"
    r"i\s+(?:said|meant|mean)\b|change\s+it\b|make\s+it\b|not\b)",
    re.I,
)
# Ordinal words for picking from a list ("the second one"). Bare "one"/"two" are
# deliberately excluded — "the second ONE" must resolve to 2, not 1.
_ORDINALS = {
    "first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2,
    "fourth": 3, "4th": 3, "fifth": 4, "5th": 4,
}

# Mid-collection replies that are clearly NOT answers to the pending slot —
# general-knowledge / chitchat. Used so collection never traps the user on
# "what time?" when they asked "what is cricket?". Productivity-adjacent
# wording is excluded so "what's on my calendar" still routes to tools.
_UNRELATED_CHAT_RE = re.compile(
    r"^\s*(?:"
    r"what\s+does\s+\w[\w\s-]{0,40}\s+mean\b|"
    r"what(?:'s|\s+is|\s+are)\s+(?!my\b|the\s+time\b|the\s+date\b|the\s+title\b|"
    r"the\s+name\b|on\b|in\b)"
    r".{0,80}$|"
    r"who(?:'s|\s+is|\s+are)\s+(?!coming\b|invited\b|free\b|available\b).{0,80}$|"
    r"(?:please\s+)?(?:tell|say)\s+(?:me\s+)?a\s+joke\b|"
    r"tell\s+me\s+(?:about\s+)?(?!my\b).{0,60}$|"
    r"explain\s+(?:what|how|why|this|quantum)\b"
    r")",
    re.I,
)
_PRODUCTIVITY_CUE = re.compile(
    r"\b(?:calendar|email|e-?mail|inbox|meeting|event|appointment|task|remind|"
    r"contact|schedule|travel|directions?|weather|maps?)\b",
    re.I,
)
# Fresh tool-shaped asks mid-collection ("Show today's emails", "What address
# is at latitude…", "directions to X") — not a slot fill / confirm answer.
# Must cover Maps/Weather/Travel as well as mail/calendar, else a pending
# attendee/conflict micro-prompt swallows an unrelated new task (QA MAP-001).
_FRESH_TOOL_REQUEST_RE = re.compile(
    r"^\s*(?:please\s+)?(?:"
    r"(?:show|list|search|find|check|open|read|get)\b.{0,60}\b"
    r"(?:e-?mails?|mails?|inbox|calendar|tasks?|contacts?|directions?|"
    r"weather|maps?|address|route)\b|"
    r"(?:create|add|schedule|book|cancel|delete|edit|update)\b.{0,40}\b"
    r"(?:event|meeting|task|contact|appointment)\b|"
    r"what(?:'s|\s+is|\s+are)\b.{0,100}\b"
    r"(?:weather|temperature|forecast|directions?)\b|"
    r"what\b.{0,80}\baddress\b|"
    r"(?:directions?|route)\b.{0,60}\b(?:to|from|for|between)\b|"
    r".{0,160}\b(?:latitude|longitude)\b"
    r")",
    re.I,
)


def looks_like_unrelated_chat(message: str) -> bool:
    """True when a mid-collection reply is out-of-domain chitchat/knowledge.

    Deliberately narrow: uncertain fillers ("hmm not sure") stay as slot
    attempts so we re-ask; supported tool asks are left to ``_detect_tool``.
    """
    text = (message or "").strip()
    if not text or len(text) > 160:
        return False
    if _PRODUCTIVITY_CUE.search(text):
        return False
    return bool(_UNRELATED_CHAT_RE.search(text))


def _strip_correction(text: str) -> str:
    """Remove the correction framing, leaving just the corrected content."""
    stripped = _CORRECTION_LEADIN.sub("", text or "", count=1).strip(" ,.!")
    return stripped or (text or "").strip()


def _deterministic_followup(message: str, candidates: list | None) -> dict:
    """Rule-based follow-up interpretation — the fallback when the LLM is off or
    fails. Uses the same primitives the rest of the codebase already trusts
    (slot_filler yes/no, confirmation.is_cancellation, ordinal words)."""
    text = (message or "").strip()
    if not text:
        return {"kind": UNCLEAR, "value": None, "index": None, "confirm": None}

    # Bailing out of the whole task.
    if confirmation.is_cancellation(text):
        return {"kind": CANCELLATION, "value": None, "index": None, "confirm": None}

    # Picking from a presented candidate list.
    n = len(candidates or [])
    if n:
        low = text.lower()
        if text.isdigit():
            idx = int(text) - 1
            if 0 <= idx < n:
                return {"kind": SELECTION, "value": None, "index": idx, "confirm": None}
        if re.search(r"\b(last|latest)\b", low):
            return {"kind": SELECTION, "value": None, "index": n - 1, "confirm": None}
        for word, idx in _ORDINALS.items():
            if re.search(rf"\b{re.escape(word)}\b", low) and idx < n:
                return {"kind": SELECTION, "value": None, "index": idx, "confirm": None}

    # Yes/no confirmation.
    if slot_filler.is_affirmation(text):
        return {"kind": CONFIRMATION, "value": None, "index": None, "confirm": True}
    if slot_filler.is_decline(text):
        return {"kind": CONFIRMATION, "value": None, "index": None, "confirm": False}

    # A correction (conversational framing around a replacement value).
    if _CORRECTION_CUE.search(text):
        return {"kind": CORRECTION, "value": _strip_correction(text), "index": None, "confirm": None}

    # Out-of-domain chitchat / knowledge — not an answer to the pending slot.
    if looks_like_unrelated_chat(text):
        return {"kind": NEW_INTENT, "value": None, "index": None, "confirm": None}

    # A clear new tool request ("Show today's emails") while a slot is pending.
    if _FRESH_TOOL_REQUEST_RE.search(text):
        return {"kind": NEW_INTENT, "value": None, "index": None, "confirm": None}

    # Otherwise: a plain answer supplying the asked-for value.
    return {"kind": SLOT_VALUE, "value": text, "index": None, "confirm": None}


def interpret_followup(config, message: str, *, intent: str, collected: dict | None = None,
                       asked: list | None = None, candidates: list | None = None,
                       history: str | None = None, now: datetime | None = None) -> dict:
    """Interpret a reply while a workflow is awaiting input.

    Returns ``{"kind", "value", "index", "confirm"}`` where ``kind`` is one of
    the module constants (SLOT_VALUE/CORRECTION/CONFIRMATION/SELECTION/
    CANCELLATION/NEW_INTENT/UNCLEAR). LLM-first with a deterministic fallback;
    never raises.

    ``candidates`` is the list of things the user was asked to choose between
    (their display labels), used both to prompt the LLM and to resolve ordinals
    deterministically.
    """
    verdict = llm_extractor.interpret_followup(
        config, message, intent=intent, collected=collected or {},
        asked=asked or [], candidates=candidates, history=history, now=now,
    )
    if verdict is not None:
        # Trust the LLM's kind, but backfill a missing value/index from the
        # deterministic reading so downstream code always has something usable.
        if verdict["kind"] == CORRECTION and not verdict.get("value"):
            verdict["value"] = _strip_correction(message)
        if verdict["kind"] == SELECTION and verdict.get("index") is None:
            det = _deterministic_followup(message, candidates)
            verdict["index"] = det.get("index")
        return verdict
    return _deterministic_followup(message, candidates)


# ===========================================================================
# 3. Conversation decision layer (turn kind before routing)
# ===========================================================================

# Named decisions for every chat turn. ``classify_turn`` only classifies — it
# never picks a tool, mutates state, or executes. ``collect_service`` remains the
# executor and maps each decision onto existing handlers.
CONTINUE = "continue"
ANSWER_PENDING = "answer_pending"
MODIFY_ACTIVE = "modify_active"
NEW_REQUEST = "new_request"
CANCEL = "cancel"
GENERAL_QUERY = "general_query"
OUT_OF_SCOPE = "out_of_scope"

# Confirm-shaped replies to a structured pending prompt (yes / no / digit / email).
_CONFIRM_SHAPE_RE = re.compile(
    r"^\s*(?:yes|yep|yeah|yup|sure|ok|okay|no|nah|nope|please|"
    r"\d{1,2}|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\s*$",
    re.I,
)
# Follow-up modifications of an already-active event ("invite X", "move it").
_MODIFY_ACTIVE_RE = re.compile(
    r"^\s*(?:please\s+)?(?:"
    r"(?:add|invite|include|remove|drop)\b.{0,40}|"
    r"(?:move|reschedule|rename|change|update|extend|shorten)\b.{0,60}|"
    r"(?:make\s+it|set\s+it\s+to|change\s+(?:the\s+)?(?:title|time|location))\b"
    r")",
    re.I,
)


def _decision(decision: str, *, verdict: dict | None = None,
              inquiry: str | None = None) -> dict:
    return {"decision": decision, "verdict": verdict, "inquiry": inquiry}


def classify_turn(
    config,
    message: str,
    *,
    mid_collection: bool = False,
    pending_prompt: str | None = None,
    intent: str | None = None,
    collected: dict | None = None,
    asked: list | None = None,
    candidates: list | None = None,
    history: str | None = None,
    now: datetime | None = None,
    has_active_entity: bool = False,
) -> dict:
    """Classify what the latest message means before any tool routing.

    Returns ``{"decision", "verdict", "inquiry"}``. Does not route tools or
    mutate conversation state. Order (first match wins):

    1. CANCEL — explicit abort while a workflow/prompt is open
    2. ANSWER_PENDING — structured confirm/pick for a pending prompt
    3. Mid-collection ``interpret_followup`` → CONTINUE / MODIFY_ACTIVE /
       ANSWER_PENDING / CANCEL / NEW_REQUEST / OUT_OF_SCOPE
    4. MODIFY_ACTIVE — follow-up edit of an active entity (fresh turn)
    5. GENERAL_QUERY — connection/capability inquiry
    6. NEW_REQUEST — everything else (caller still runs ``_detect_tool``)
    """
    text = (message or "").strip()
    in_flight = bool(mid_collection or pending_prompt)

    if in_flight and confirmation.is_cancellation(text):
        return _decision(CANCEL)

    if pending_prompt:
        # Structured micro-prompt (conflict / attendee / provider / …). Confirm-
        # shaped replies and non-offtopic text stay on that prompt; a clear new
        # tool ask or unrelated chitchat escapes.
        if _CONFIRM_SHAPE_RE.match(text) or slot_filler.is_affirmation(text) \
                or slot_filler.is_decline(text):
            return _decision(ANSWER_PENDING)
        if looks_like_unrelated_chat(text):
            return _decision(OUT_OF_SCOPE)
        if _FRESH_TOOL_REQUEST_RE.search(text):
            return _decision(NEW_REQUEST)
        # Default: let the existing resume handler interpret the reply.
        return _decision(ANSWER_PENDING)

    if mid_collection:
        verdict = interpret_followup(
            config, text, intent=intent or "", collected=collected or {},
            asked=asked or [], candidates=candidates, history=history, now=now,
        )
        kind = verdict.get("kind")
        if kind == CANCELLATION:
            return _decision(CANCEL, verdict=verdict)
        if kind == CORRECTION:
            return _decision(MODIFY_ACTIVE, verdict=verdict)
        if kind in (CONFIRMATION, SELECTION):
            return _decision(ANSWER_PENDING, verdict=verdict)
        if kind == NEW_INTENT:
            if looks_like_unrelated_chat(text):
                return _decision(OUT_OF_SCOPE, verdict=verdict)
            return _decision(NEW_REQUEST, verdict=verdict)
        if kind == SLOT_VALUE:
            return _decision(CONTINUE, verdict=verdict)
        # UNCLEAR — keep collecting (re-ask) rather than offtopic.
        return _decision(CONTINUE, verdict=verdict)

    if has_active_entity and _MODIFY_ACTIVE_RE.search(text) \
            and not confirmation.is_cancellation(text):
        return _decision(MODIFY_ACTIVE)

    inquiry = classify_inquiry(config, text, history=history)
    if inquiry in ("connection", "capability"):
        return _decision(GENERAL_QUERY, inquiry=inquiry)

    return _decision(NEW_REQUEST)
