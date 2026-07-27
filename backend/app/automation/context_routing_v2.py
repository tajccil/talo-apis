"""Context-aware tool routing V2 — deterministic follow-up classification and
active-result-set reuse.

Adapts existing Conversation fields (``email_context``, calendar memory keys)
into a versioned ActiveResultSet view. Short-circuits analytical / selection /
correction follow-ups so they do not become fresh searches or wrong-integration
tool calls.

Gated by ``CONTEXT_AWARE_TOOL_ROUTING_V2``. Does not change LLM models, sampling,
or connector retrieval internals.
"""
from __future__ import annotations

import logging
import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

log = logging.getLogger("app.automation.tool_decision")

SCHEMA_VERSION = 2

FollowUpKind = Literal[
    "retrieval",
    "analysis",
    "refinement",
    "selection",
    "inspection",
    "action",
    "correction",
    "switch",
    "new",
]

IntegrationSource = Literal["gmail", "calendar", "contacts", "tasks", "unknown"]

# --- signals -----------------------------------------------------------------

_ANALYSIS_RE = re.compile(
    r"\b("
    r"which\s+(ones?|of\s+(these|them|those)|emails?|messages?|mails?|meetings?|events?|contacts?)"
    r"|should\s+i\s+(read|open|priorit|focus|reply|respond|act)"
    r"|what\s+should\s+i\s+(read|open|priorit|focus|reply|respond|do\s+first)"
    r"|priorit\w*|most\s+important|need(?:s)?\s+(?:a\s+)?reply"
    r"|need(?:s)?\s+action|actionable|time[- ]?sensitive"
    r"|classify|categor\w*|rank(?:\s+them)?|triage"
    r"|which\s+(?:need|require|look)\b"
    r"|conflict(?:s|ing)?|overlap(?:s|ping)?"
    r"|based\s+on\s+(?:these|those|the\s+list)"
    r"|the\s+emails?\s+you\s+(?:listed|showed|displayed)"
    r")\b",
    re.I,
)

_SELECTION_RE = re.compile(
    r"\b("
    r"(?:the\s+)?(?:first|second|third|fourth|fifth|1st|2nd|3rd|4th|5th|last|oldest)"
    r"(?:\s+(?:one|email|message|mail|event|meeting|contact))?"
    r"|number\s+\d{1,2}|#\s*\d{1,2}"
    r"|open\s+(?:the\s+)?(?:first|second|third|that|it|this)"
    r"|pick\s+(?:the\s+)?(?:first|second|third)"
    r")\b",
    re.I,
)

_INSPECTION_RE = re.compile(
    r"\b("
    r"open\s+it|read\s+it|what\s+does\s+it\s+say|summar(?:y|ise|ize)\s+(?:it|that|the)"
    r"|show\s+(?:me\s+)?(?:the\s+)?(?:body|details|description|full)"
    r"|the\s+(?:notes|attachment|pdf|document)"
    r")\b",
    re.I,
)

_REFINEMENT_RE = re.compile(
    r"^(?:\s*(?:only|just|filter|narrow|from|unread|starred|today|yesterday|"
    r"this\s+week|last\s+week|with\s+attachments?)\b)",
    re.I,
)

_CORRECTION_RE = re.compile(
    r"\b("
    r"(?:no|nope|actually|wait)[,!]?\s+(?:i\s+)?meant"
    r"|i\s+meant\s+the\s+(?:emails?|mails?|messages?|calendar|meetings?|events?|contacts?)"
    r"|not\s+(?:the\s+)?(?:calendar|meetings?|events?|linkedin|contacts?|tasks?)"
    r"|go\s+back\s+to\s+(?:the\s+)?(?:emails?|mails?|messages?|calendar|contacts?)"
    r")\b",
    re.I,
)

_SWITCH_RE = re.compile(
    r"\b("
    r"(?:check|switch\s+to|look\s+at|use)\s+(?:my\s+)?(?:calendar|gmail|email|outlook|contacts?|tasks?|linkedin)"
    r"|instead\b.*\b(?:calendar|gmail|email|contacts?|linkedin)"
    r"|actually,?\s+check\s+\w+"
    r")\b",
    re.I,
)

_ACTION_RE = re.compile(
    r"\b("
    r"reply|respond|forward|delete|archive|mark\s+as\s+read|"
    r"complete(?:\s+them|\s+all)?|snooze|reschedule|cancel\s+(?:it|the)|"
    r"add\s+(?:it|them)\s+to\s+(?:my\s+)?calendar|invite|rsvp"
    r")\b",
    re.I,
)

_RETRIEVAL_RE = re.compile(
    r"\b("
    r"(?:show|list|find|search|get|fetch|any|what(?:'s|s)?)\s+.+\b"
    r"(?:emails?|mails?|messages?|unread|inbox|meetings?|events?|calendar|"
    r"contacts?|tasks?|to-?dos?)"
    r"|unread\s+(?:emails?|mails?|messages?)"
    r"|emails?\s+from\b|messages?\s+from\b"
    r"|meetings?\s+(?:today|tomorrow|this\s+week|next\s+week)"
    r")\b",
    re.I,
)

_EMAIL_SOURCE_RE = re.compile(
    r"\b(e-?mails?|mails?|messages?|inbox|gmail|outlook\s+mail)\b", re.I,
)
_CALENDAR_SOURCE_RE = re.compile(
    r"\b(calendar|meetings?|events?|appointments?|schedule)\b", re.I,
)
_CONTACTS_SOURCE_RE = re.compile(r"\b(contacts?|address\s+book)\b", re.I)
_LINKEDIN_RE = re.compile(r"\blinkedin\b", re.I)

_ORDINAL_INDEX = {
    "first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2,
    "fourth": 3, "4th": 3, "fifth": 4, "5th": 4,
}

# Subject-only priority cues (qualified estimates — never claim body facts).
_URGENT_SUBJECT_RE = re.compile(
    r"\b("
    r"urgent|asap|action\s+required|respond\s+by|r\.?s\.?v\.?p|"
    r"deadline|due\s+today|due\s+tomorrow|final\s+notice|"
    r"failed|failure|outage|down|critical|p0|p1|"
    r"verif\w*|otp|security\s+code|password\s+reset|"
    r"invoice|payment\s+due|approv\w*"
    r")\b",
    re.I,
)
_NEWSLETTER_SUBJECT_RE = re.compile(
    r"\b(newsletter|digest|unsubscribe|promo(?:tion)?s?|deal\s+of|weekly\s+update|"
    r"daily\s+update|notification)\b",
    re.I,
)


@dataclass
class ActiveResultSet:
    id: str
    source: IntegrationSource
    kind: str
    items: list[dict]
    query: str | None = None
    filters: dict | None = None
    created_at: str | None = None
    last_referenced_at: str | None = None
    complete: bool = False
    page_token: str | None = None
    schema_version: int = SCHEMA_VERSION

    @property
    def count(self) -> int:
        return len(self.items or [])

    def sufficient_for_analysis(self) -> bool:
        return self.count > 0


@dataclass
class ToolDecision:
    follow_up_kind: FollowUpKind
    active_source: IntegrationSource | None = None
    result_set_id: str | None = None
    resolved_refs: list[str] = field(default_factory=list)
    selected_tool: str | None = None
    reason: str = ""
    reuse_context: bool = False
    shadow_disagree: bool | None = None

    def log(self) -> dict[str, Any]:
        payload = asdict(self)
        try:
            log.info(
                "tool_decision kind=%s source=%s result_set=%s tool=%s "
                "reuse=%s reason=%s",
                self.follow_up_kind,
                self.active_source,
                self.result_set_id,
                self.selected_tool,
                self.reuse_context,
                (self.reason or "")[:200],
            )
        except Exception:  # noqa: BLE001
            pass
        return payload


def flag_enabled(config: dict | Any | None) -> bool:
    """True when V2 short-circuits should run. Accepts Flask config mapping or
    anything with ``.get``; missing key defaults to True (flag default)."""
    if config is None:
        return True
    getter = getattr(config, "get", None)
    if callable(getter):
        val = getter("CONTEXT_AWARE_TOOL_ROUTING_V2", True)
    else:
        val = getattr(config, "CONTEXT_AWARE_TOOL_ROUTING_V2", True)
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes", "on")
    return bool(val)


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def build_email_result_set(email_context: dict | None) -> ActiveResultSet | None:
    """Adapt ``Conversation.email_context`` into an ActiveResultSet."""
    if not email_context:
        return None
    items = list(email_context.get("results") or [])
    if not items:
        # Prefer nested v2 blob if present without legacy results.
        nested = email_context.get("active_result_set") or {}
        items = list(nested.get("items") or [])
    if not items:
        return None
    nested = email_context.get("active_result_set") or {}
    return ActiveResultSet(
        id=str(nested.get("id") or email_context.get("result_set_id") or "email-active"),
        source="gmail",
        kind="email_list",
        items=items,
        query=nested.get("query") or email_context.get("query"),
        filters=nested.get("filters") or email_context.get("filters"),
        created_at=nested.get("created_at") or email_context.get("created_at"),
        last_referenced_at=nested.get("last_referenced_at") or email_context.get("last_referenced_at"),
        complete=bool(nested.get("complete", email_context.get("complete", False))),
        page_token=nested.get("page_token") or email_context.get("page_token"),
        schema_version=int(email_context.get("schema_version") or nested.get("schema_version") or 1),
    )


def build_calendar_result_set(calendar_context: dict | None) -> ActiveResultSet | None:
    """Prefer last_search_results, else lastEvents."""
    if not calendar_context:
        return None
    search = calendar_context.get("last_search_results")
    items: list[dict] = []
    if isinstance(search, list) and search:
        items = [x for x in search if isinstance(x, dict)]
    elif isinstance(search, dict) and search.get("events"):
        items = [x for x in search["events"] if isinstance(x, dict)]
    if not items:
        events = calendar_context.get("lastEvents") or []
        items = [x for x in events if isinstance(x, dict)]
    if not items:
        return None
    return ActiveResultSet(
        id=str(calendar_context.get("result_set_id") or "calendar-active"),
        source="calendar",
        kind="calendar_event_list",
        items=items,
        query=None,
        created_at=None,
        complete=True,
    )


def build_contacts_result_set(calendar_context: dict | None) -> ActiveResultSet | None:
    if not calendar_context:
        return None
    items = [
        x for x in (calendar_context.get("last_contact_results") or [])
        if isinstance(x, dict)
    ]
    if not items:
        return None
    return ActiveResultSet(
        id="contacts-active",
        source="contacts",
        kind="contact_list",
        items=items,
        complete=True,
    )


def enrich_email_context(
    results: list[dict],
    *,
    query: str | None = None,
    complete: bool = False,
    page_token: str | None = None,
    prior: dict | None = None,
    max_recent: int = 5,
) -> dict:
    """Build a backward-compatible email_context blob with schema_version 2."""
    now = _utcnow_iso()
    rs_id = f"email-{uuid.uuid4().hex[:10]}"
    active = {
        "id": rs_id,
        "source": "gmail",
        "kind": "email_list",
        "items": results,
        "query": query,
        "created_at": now,
        "last_referenced_at": now,
        "complete": complete,
        "page_token": page_token,
        "schema_version": SCHEMA_VERSION,
    }
    recent = list((prior or {}).get("recent_result_sets") or [])
    old_active = (prior or {}).get("active_result_set")
    if old_active and old_active.get("items"):
        recent.insert(0, old_active)
    recent = recent[:max_recent]
    return {
        "schema_version": SCHEMA_VERSION,
        "active_source": "gmail",
        "result_set_id": rs_id,
        "results": results,  # legacy readers
        "active_result_set": active,
        "recent_result_sets": recent,
        "query": query,
        "complete": complete,
        "page_token": page_token,
        "created_at": now,
        "last_referenced_at": now,
    }


def touch_result_set(email_context: dict | None) -> dict | None:
    if not email_context:
        return None
    out = dict(email_context)
    now = _utcnow_iso()
    out["last_referenced_at"] = now
    nested = dict(out.get("active_result_set") or {})
    if nested:
        nested["last_referenced_at"] = now
        out["active_result_set"] = nested
    return out


def detect_explicit_source(message: str) -> IntegrationSource | None:
    low = message or ""
    if _LINKEDIN_RE.search(low):
        # No LinkedIn integration — treat as explicit switch request to unknown.
        return "unknown"
    if _EMAIL_SOURCE_RE.search(low) and not _CALENDAR_SOURCE_RE.search(low):
        return "gmail"
    if _CALENDAR_SOURCE_RE.search(low) and not _EMAIL_SOURCE_RE.search(low):
        return "calendar"
    if _CONTACTS_SOURCE_RE.search(low):
        return "contacts"
    return None


def classify_follow_up(
    message: str,
    *,
    email_rs: ActiveResultSet | None = None,
    calendar_rs: ActiveResultSet | None = None,
    contacts_rs: ActiveResultSet | None = None,
    active_source: IntegrationSource | None = None,
) -> tuple[FollowUpKind, ToolDecision]:
    """Deterministic follow-up taxonomy. Prefer correction/switch/analysis over
    retrieval when an active result set exists."""
    text = (message or "").strip()
    low = text.lower()
    has_any = bool(
        (email_rs and email_rs.sufficient_for_analysis())
        or (calendar_rs and calendar_rs.sufficient_for_analysis())
        or (contacts_rs and contacts_rs.sufficient_for_analysis())
    )

    if _CORRECTION_RE.search(low):
        target = detect_explicit_source(text) or "gmail"
        d = ToolDecision(
            follow_up_kind="correction",
            active_source=target if target != "unknown" else active_source,
            reason="correction_restore_source",
            reuse_context=True,
        )
        return "correction", d

    if _SWITCH_RE.search(low) and detect_explicit_source(text):
        target = detect_explicit_source(text)
        d = ToolDecision(
            follow_up_kind="switch",
            active_source=target,
            reason="explicit_integration_switch",
            reuse_context=False,
        )
        return "switch", d

    # Analytical over an existing set — must beat retrieval keyword overlaps
    # ("which emails…" would also look like retrieval).
    if has_any and _ANALYSIS_RE.search(low):
        source = _prefer_source_for_analysis(
            text, active_source, email_rs, calendar_rs, contacts_rs,
        )
        rs = _rs_for_source(source, email_rs, calendar_rs, contacts_rs)
        d = ToolDecision(
            follow_up_kind="analysis",
            active_source=source,
            result_set_id=rs.id if rs else None,
            reason="analyze_active_results_without_search",
            reuse_context=True,
            selected_tool=None,
        )
        return "analysis", d

    if has_any and _SELECTION_RE.search(low) and not _RETRIEVAL_RE.search(low):
        source = active_source or _prefer_source_for_analysis(
            text, active_source, email_rs, calendar_rs, contacts_rs,
        )
        rs = _rs_for_source(source, email_rs, calendar_rs, contacts_rs)
        d = ToolDecision(
            follow_up_kind="selection",
            active_source=source,
            result_set_id=rs.id if rs else None,
            reason="select_from_active_results",
            reuse_context=True,
        )
        return "selection", d

    if has_any and _INSPECTION_RE.search(low) and not _RETRIEVAL_RE.search(low):
        source = active_source or "gmail"
        rs = _rs_for_source(source, email_rs, calendar_rs, contacts_rs)
        d = ToolDecision(
            follow_up_kind="inspection",
            active_source=source,
            result_set_id=rs.id if rs else None,
            reason="inspect_selected_or_newest",
            reuse_context=True,
        )
        return "inspection", d

    if has_any and _REFINEMENT_RE.search(low):
        d = ToolDecision(
            follow_up_kind="refinement",
            active_source=active_source or "gmail",
            reason="refine_prior_search",
            reuse_context=False,
        )
        return "refinement", d

    if _ACTION_RE.search(low) and has_any and not _RETRIEVAL_RE.search(low):
        d = ToolDecision(
            follow_up_kind="action",
            active_source=active_source,
            reason="action_on_resolved_target",
            reuse_context=True,
        )
        return "action", d

    if _RETRIEVAL_RE.search(low):
        d = ToolDecision(
            follow_up_kind="retrieval",
            active_source=detect_explicit_source(text),
            reason="new_retrieval_criteria",
            reuse_context=False,
        )
        return "retrieval", d

    d = ToolDecision(
        follow_up_kind="new",
        active_source=active_source,
        reason="unclassified_new_or_passthrough",
        reuse_context=False,
    )
    return "new", d


def _prefer_source_for_analysis(
    message: str,
    active_source: IntegrationSource | None,
    email_rs: ActiveResultSet | None,
    calendar_rs: ActiveResultSet | None,
    contacts_rs: ActiveResultSet | None,
) -> IntegrationSource:
    explicit = detect_explicit_source(message)
    if explicit and explicit != "unknown":
        return explicit
    # Demonstratives ("which ones", "these") → active source if set.
    if active_source in ("gmail", "calendar", "contacts"):
        if active_source == "gmail" and email_rs:
            return "gmail"
        if active_source == "calendar" and calendar_rs:
            return "calendar"
        if active_source == "contacts" and contacts_rs:
            return "contacts"
    if email_rs and email_rs.sufficient_for_analysis():
        return "gmail"
    if calendar_rs and calendar_rs.sufficient_for_analysis():
        return "calendar"
    if contacts_rs and contacts_rs.sufficient_for_analysis():
        return "contacts"
    return active_source or "unknown"


def _rs_for_source(
    source: IntegrationSource | None,
    email_rs: ActiveResultSet | None,
    calendar_rs: ActiveResultSet | None,
    contacts_rs: ActiveResultSet | None,
) -> ActiveResultSet | None:
    if source == "gmail":
        return email_rs
    if source == "calendar":
        return calendar_rs
    if source == "contacts":
        return contacts_rs
    return email_rs or calendar_rs or contacts_rs


def selected_index(message: str, count: int) -> int | None:
    if count <= 0:
        return None
    low = (message or "").lower()
    if re.search(r"\b(last|oldest|earliest|bottom)\b", low):
        return count - 1
    for word, idx in _ORDINAL_INDEX.items():
        if re.search(rf"\b{re.escape(word)}\b", low):
            return idx if idx < count else None
    m = re.search(r"\b(?:number\s+|#\s*)?(\d{1,2})(?:st|nd|rd|th)?\b", low)
    if m:
        idx = int(m.group(1)) - 1
        if 0 <= idx < count:
            return idx
    return None


def select_from_result_set(
    message: str, rs: ActiveResultSet | None,
) -> dict | None:
    if not rs or not rs.items:
        return None
    idx = selected_index(message, len(rs.items))
    if idx is None:
        return None
    return rs.items[idx]


# --- subject-only email analysis ---------------------------------------------

def _email_subject_score(item: dict) -> tuple[int, str]:
    subject = item.get("subject") or ""
    sender = item.get("from") or ""
    hay = f"{subject} {sender}"
    if _NEWSLETTER_SUBJECT_RE.search(hay):
        return (0, "looks like automated/newsletter mail from the subject")
    if _URGENT_SUBJECT_RE.search(hay):
        return (3, "subject suggests time-sensitivity or a required response")
    # Direct human-ish sender (not noreply) gets a mild boost — still qualified.
    if sender and not re.search(r"noreply|no-reply|notifications?@", sender, re.I):
        return (1, "appears to be from a person (subject-only signal)")
    return (1, "no strong subject signal")


def analyze_email_result_set(message: str, rs: ActiveResultSet) -> str:
    """Qualified, subject-only ranking/classification. Never invents body facts."""
    items = list(rs.items)
    scored = []
    for i, item in enumerate(items):
        score, why = _email_subject_score(item)
        scored.append((score, i, item, why))
    scored.sort(key=lambda t: (-t[0], t[1]))

    low = (message or "").lower()
    want_reply = bool(re.search(r"reply|respond", low))
    want_action_today = bool(re.search(r"today|action", low))
    want_classify = bool(re.search(r"classif|categor", low))

    n = len(items)
    subset_note = ""
    if not rs.complete:
        subset_note = (
            f" I'm ranking the {n} emails currently shown"
            f"{' for this list' if not rs.query else ''} — not necessarily your full mailbox."
        )

    if want_classify:
        lines = [
            f"Based on subject lines only, here's a rough classification of "
            f"the {n} listed emails:{subset_note}"
        ]
        for score, _i, item, why in scored:
            label = "likely automated" if score == 0 else (
                "possibly time-sensitive" if score >= 3 else "informational / unclear"
            )
            subj = item.get("subject") or "(no subject)"
            frm = item.get("from") or "unknown sender"
            lines.append(f"• {label}: {frm} — {subj} ({why})")
        return "\n".join(lines)

    # Default: prioritize / which to read first / need reply / action.
    top = [t for t in scored if t[0] >= 3] or scored[: min(3, n)]
    lines = [
        f"Based on the subject lines of the {n} emails in this conversation"
        f"{' (displayed subset)' if not rs.complete else ''}, "
        f"I'd start with these:{subset_note}"
    ]
    for rank, (_score, _i, item, why) in enumerate(top[:5], 1):
        subj = item.get("subject") or "(no subject)"
        frm = item.get("from") or "unknown sender"
        lines.append(f"{rank}. {frm} — {subj}. ({why.capitalize()}.)")
    if want_reply:
        lines.append(
            "I can't confirm who is waiting on a reply without opening the bodies; "
            "subjects alone only suggest which look response-oriented."
        )
    if want_action_today:
        lines.append(
            "Treat any 'due today' / 'action required' wording in subjects as a hint only."
        )
    rest = n - len(top[:5])
    if rest > 0:
        lines.append(
            f"The other {rest} look lower priority from subjects alone "
            f"(newsletters/notifications or no urgency cues)."
        )
    return "\n".join(lines)


def analyze_calendar_result_set(message: str, rs: ActiveResultSet) -> str:
    """Overlap / 'which of these' analysis over cached events — no new search."""
    items = list(rs.items)
    n = len(items)
    low = (message or "").lower()

    def _start(ev: dict) -> str:
        return str(
            ev.get("start")
            or (ev.get("startDate") or "")
            or ((ev.get("start") or {}) if isinstance(ev.get("start"), dict) else "")
            or ""
        )

    def _title(ev: dict) -> str:
        return (ev.get("summary") or ev.get("title") or ev.get("subject") or "(untitled)").strip()

    # Simple overlap: same calendar day + overlapping clock if ISO-ish.
    conflicts: list[tuple[dict, dict]] = []
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            a, b = items[i], items[j]
            sa, sb = _start(a)[:16], _start(b)[:16]
            if sa and sb and sa[:10] == sb[:10] and sa == sb:
                conflicts.append((a, b))

    if re.search(r"conflict|overlap", low):
        if not conflicts:
            titles = "; ".join(_title(e) for e in items[:8])
            return (
                f"Looking at the {n} events already listed, I don't see obvious "
                f"same-slot overlaps from the cached times. Listed: {titles}."
            )
        bits = [
            f"• {_title(a)} and {_title(b)} appear to share a start time"
            for a, b in conflicts[:5]
        ]
        return (
            f"Based on the {n} events already in context, possible conflicts:\n"
            + "\n".join(bits)
        )

    # Generic "which of these / which meetings"
    lines = [f"From the {n} events already listed in this conversation:"]
    for i, ev in enumerate(items[:10], 1):
        when = _start(ev) or "time unknown"
        lines.append(f"{i}. {_title(ev)} — {when}")
    if n > 10:
        lines.append(f"…and {n - 10} more in the cached list.")
    return "\n".join(lines)


def analyze_contacts_result_set(message: str, rs: ActiveResultSet) -> str:
    items = list(rs.items)
    idx = selected_index(message, len(items))
    if idx is not None:
        c = items[idx]
        name = c.get("name") or c.get("displayName") or c.get("email") or "that contact"
        email = c.get("email") or c.get("emailAddress") or ""
        phone = c.get("phone") or c.get("phoneNumber") or ""
        parts = [f"Selected contact #{idx + 1}: {name}."]
        if email:
            parts.append(f"Email: {email}.")
        if phone:
            parts.append(f"Phone: {phone}.")
        return " ".join(parts)
    lines = [f"From the {len(items)} contacts already listed:"]
    for i, c in enumerate(items[:10], 1):
        name = c.get("name") or c.get("displayName") or c.get("email") or "(unnamed)"
        lines.append(f"{i}. {name}")
    return "\n".join(lines)


def should_block_wrong_source_tool(
    message: str,
    *,
    kind: FollowUpKind,
    active_source: IntegrationSource | None,
) -> bool:
    """True when a misroute is likely (e.g. calendar after email analysis ask)."""
    if kind != "analysis":
        return False
    if active_source == "gmail":
        # Analytical email follow-up must not be answered via calendar/linkedin.
        if _CALENDAR_SOURCE_RE.search(message or "") and _EMAIL_SOURCE_RE.search(message or ""):
            return False  # explicit both — let normal routing clarify
        if re.search(r"\b(calendar|linkedin)\b", message or "", re.I) and not _EMAIL_SOURCE_RE.search(
            message or "",
        ):
            return False
        # "which ones should I read" with gmail active → block calendar hijack
        return True
    return False


def try_context_short_circuit(
    message: str,
    *,
    config: dict | Any | None,
    email_context: dict | None,
    calendar_context: dict | None,
) -> dict | None:
    """If V2 applies and can answer from active results, return a collect-style
    envelope. Otherwise None (caller continues normal routing).

    Envelope shape matches collect_service terminal replies:
    ``{matched: False, reply, message, tool_decision?}``.
    """
    if not flag_enabled(config):
        return None

    email_rs = build_email_result_set(email_context)
    calendar_rs = build_calendar_result_set(calendar_context)
    contacts_rs = build_contacts_result_set(calendar_context)

    active_source: IntegrationSource | None = None
    if email_context and email_context.get("active_source"):
        active_source = email_context.get("active_source")  # type: ignore[assignment]
    elif email_rs:
        active_source = "gmail"
    elif calendar_context and calendar_context.get("active_event"):
        active_source = "calendar"
    elif contacts_rs:
        active_source = "contacts"
    elif calendar_rs:
        active_source = "calendar"

    kind, decision = classify_follow_up(
        message,
        email_rs=email_rs,
        calendar_rs=calendar_rs,
        contacts_rs=contacts_rs,
        active_source=active_source,
    )
    decision.log()

    if kind == "correction":
        target = decision.active_source or detect_explicit_source(message) or "gmail"
        if target == "gmail" and email_rs:
            # Restore: answer readiness; if also analytical phrasing, analyze.
            if _ANALYSIS_RE.search(message or "") or re.search(
                r"\b(emails?|mails?|messages?)\b", message or "", re.I,
            ):
                # Pure correction like "No, I meant the emails" — acknowledge restore.
                if not _ANALYSIS_RE.search(message or ""):
                    decision.reuse_context = True
                    decision.reason = "correction_restore_gmail"
                    return {
                        "matched": False,
                        "reply": "context_correction",
                        "message": (
                            "Got it — using the email list from this conversation. "
                            "What would you like to know about those emails?"
                        ),
                        "tool_decision": decision.log(),
                    }
                text = analyze_email_result_set(message, email_rs)
                return {
                    "matched": False,
                    "reply": "email_analysis",
                    "message": text,
                    "tool_decision": decision.log(),
                }
        if target == "calendar" and calendar_rs:
            return {
                "matched": False,
                "reply": "context_correction",
                "message": (
                    "Got it — switching back to the calendar events already listed. "
                    "What should I check about them?"
                ),
                "tool_decision": decision.log(),
            }
        return None

    if kind == "analysis":
        source = decision.active_source or active_source
        # LinkedIn-in-Gmail isolation: never invent a LinkedIn integration path.
        if _LINKEDIN_RE.search(message or "") and source == "gmail":
            # User said LinkedIn while analyzing email list — refuse wrong source.
            return {
                "matched": False,
                "reply": "context_isolation",
                "message": (
                    "I don't have a LinkedIn integration here. I can keep analysing "
                    "the emails already listed, or you can ask a new Gmail/calendar question."
                ),
                "tool_decision": decision.log(),
            }
        if source == "gmail" and email_rs:
            text = analyze_email_result_set(message, email_rs)
            decision.selected_tool = None
            decision.reuse_context = True
            return {
                "matched": False,
                "reply": "email_analysis",
                "message": text,
                "tool_decision": decision.log(),
            }
        if source == "calendar" and calendar_rs:
            text = analyze_calendar_result_set(message, calendar_rs)
            return {
                "matched": False,
                "reply": "calendar_analysis",
                "message": text,
                "tool_decision": decision.log(),
            }
        if source == "contacts" and contacts_rs:
            text = analyze_contacts_result_set(message, contacts_rs)
            return {
                "matched": False,
                "reply": "contacts_analysis",
                "message": text,
                "tool_decision": decision.log(),
            }
        return None

    if kind == "selection":
        source = decision.active_source or active_source
        if source == "contacts" and contacts_rs:
            picked = select_from_result_set(message, contacts_rs)
            if picked:
                decision.resolved_refs = [
                    str(picked.get("id") or picked.get("resourceName") or ""),
                ]
                text = analyze_contacts_result_set(message, contacts_rs)
                return {
                    "matched": False,
                    "reply": "contact_selection",
                    "message": text,
                    "selected_contact": picked,
                    "tool_decision": decision.log(),
                }
        # Email/calendar selection: let existing resolve_referenced_email /
        # event_resolution handle inspection fetch — but block literal search.
        if source == "gmail" and email_rs:
            picked = select_from_result_set(message, email_rs)
            if picked and picked.get("message_id"):
                decision.resolved_refs = [str(picked["message_id"])]
                decision.reason = "ordinal_select_email_defer_inspect"
                # Return a marker envelope? Better: return None and let deep-read
                # path run — BUT only after we prevent analysis mis-classify.
                # Selection of "open the second one" is already handled by
                # email_flow; we only short-circuit when the message is pure
                # selection without inspection verbs → identify the item.
                if not _INSPECTION_RE.search(message or "") and not re.search(
                    r"\b(open|read|summar)\b", message or "", re.I,
                ):
                    subj = picked.get("subject") or "(no subject)"
                    frm = picked.get("from") or "unknown sender"
                    return {
                        "matched": False,
                        "reply": "email_selection",
                        "message": f"That's #{(selected_index(message, email_rs.count) or 0) + 1} "
                                   f"in the list: {frm} — {subj}.",
                        "selected_email": picked,
                        "tool_decision": decision.log(),
                    }
        return None

    return None


def is_analytical_email_follow_up(message: str, email_context: dict | None) -> bool:
    """Convenience for tests / collect_service guards."""
    rs = build_email_result_set(email_context)
    if not rs:
        return False
    kind, _d = classify_follow_up(message, email_rs=rs, active_source="gmail")
    return kind == "analysis"
