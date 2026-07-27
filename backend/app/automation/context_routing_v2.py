"""Context-aware tool routing V2 — deterministic follow-up classification and
active-result-set reuse.

Adapts existing Conversation fields (``email_context``, calendar memory keys)
into a versioned ActiveResultSet view. Short-circuits analytical / selection /
correction / refinement follow-ups so they do not become fresh searches or
wrong-integration tool calls.

Gated by ``CONTEXT_AWARE_TOOL_ROUTING_V2``. Optional ``CONTEXT_ROUTING_SHADOW``
runs the classifier for disagreement logs without short-circuiting. Does not
change LLM models, sampling, or connector retrieval internals.
"""
from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

log = logging.getLogger("app.automation.tool_decision")

SCHEMA_VERSION = 2
# Bounded recent-history + age-based eviction (analysis may reuse stale sets;
# destructive actions must revalidate — see is_stale / allow_mutation).
DEFAULT_RESULT_SET_TTL_SECONDS = 2 * 60 * 60  # 2 hours
DEFAULT_MAX_RECENT_RESULT_SETS = 5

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
    r"|summar(?:y|ise|ize)\s+(?:them|these|those|the\s+(?:list|emails?|mails?|messages?))"
    r"|short\s+summary\s+of\s+(?:them|these|those)"
    r"|group\s+(?:them|these|those)"
    r")\b",
    re.I,
)

_SELECTION_RE = re.compile(
    r"\b("
    r"(?:the\s+)?(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|"
    r"1st|2nd|3rd|4th|5th|6th|7th|8th|9th|10th|last|oldest)"
    r"(?:\s+(?:one|email|message|mail|event|meeting|contact))?"
    r"|number\s+\d{1,2}|#\s*\d{1,2}"
    r"|open\s+(?:the\s+)?(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|"
    r"1st|2nd|3rd|4th|5th|6th|7th|8th|9th|10th|that|it|this|\d{1,2}(?:st|nd|rd|th)?)"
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
    r"\b("
    r"(?:only|just)\s+show\b"
    r"|filter|narrow"
    r"|remove\s+(?:newsletters?|automated|ci|notifications?)"
    r"|ignore\s+(?:ci|newsletters?|automated|linkedin|notifications?)"
    r"|only\s+(?:human|people|work|ci|unread|starred)"
    r"|just\s+(?:the\s+)?(?:ci|human|work|newsletters?|failures?)"
    r"|without\s+(?:newsletters?|automated)"
    r"|hide\s+(?:newsletters?|automated|ci)"
    r")\b"
    r"|^(?:\s*(?:only|just|filter|narrow|from|unread|starred|today|yesterday|"
    r"this\s+week|last\s+week|with\s+attachments?)\b)",
    re.I,
)

_SHOW_MORE_RE = re.compile(
    r"\b("
    r"show\s+(?:me\s+)?more"
    r"|next\s+(?:page|batch|set)"
    r"|load\s+more"
    r"|see\s+(?:the\s+)?rest"
    r")\b",
    re.I,
)

_ALL_COLLECTION_RE = re.compile(
    r"\b("
    r"all\s+(?:my\s+)?(?:unread\s+)?(?:emails?|mails?|messages?)"
    r"|every\s+(?:unread\s+)?(?:email|mail|message)"
    r"|the\s+full\s+(?:list|mailbox|inbox)"
    r"|entire\s+(?:unread\s+)?(?:list|inbox|mailbox)"
    r")\b",
    re.I,
)

_SENDER_SELECT_RE = re.compile(
    r"\b("
    r"(?:open|read|show|summar(?:y|ise|ize)|what\s+about)\s+"
    r"(?:the\s+)?(?:one|email|message|mail)\s+from\s+(?P<sender>.+?)"
    r"|(?:open|read|show)\s+(?P<sender2>[A-Z][\w.'-]+(?:\s+[A-Z][\w.'-]+)?)"
    r"(?:'s)?\s+(?:email|message|mail)"
    r")\s*$",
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

# Pronoun / plural action without an ordinal or sender pick — ask, don't guess.
_AMBIGUOUS_ACTION_RE = re.compile(
    r"\b("
    r"(?:reply|respond)\s+to\s+(?:her|him|them|it|that|this)"
    r"|delete\s+(?:those|them|these|it|that)"
    r"|archive\s+(?:those|them|these|it|that)"
    r"|forward\s+(?:it|that|them|those|these)"
    r"|complete\s+(?:those|them|these|it|all(?:\s+of\s+them)?)"
    r"|cancel\s+(?:those|them|these)"
    r"|mark\s+(?:those|them|these)\s+as\s+read"
    r")\b",
    re.I,
)

# Explicit cross-integration asks (email→calendar, calendar→email). Clarify
# rather than inventing a linked-entity workflow (deep linking stays backlog).
_CROSS_SOURCE_WORKFLOW_RE = re.compile(
    r"\b("
    r"(?:add|put|schedule|create|make)\s+(?:(?:a|an|the)\s+)?"
    r"(?:meeting|event|deadline|reminder).{0,40}\b(?:email|mail|message)\b"
    r"|(?:deadline|due\s+date)\s+(?:from|in|on)\s+(?:that|the|this)\s+(?:email|mail|message)"
    r"|add\s+(?:that|this|the)\s+deadline\b"
    r"|(?:add|put|schedule)\s+.+\b(?:to\s+)?(?:my\s+)?calendar\b"
    r"|put\s+(?:that|this)\s+(?:on|in)\s+(?:my\s+)?calendar"
    r"|email\s+(?:the\s+)?(?:attendees?|guests?|invitees?)"
    r"|send\s+(?:an?\s+)?(?:email|mail)\s+to\s+(?:the\s+)?(?:attendees?|guests?)"
    r"|invite\s+(?:everyone|them|the\s+attendees?)\s+from\s+(?:that|the|this)\s+email"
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
    "sixth": 5, "6th": 5, "seventh": 6, "7th": 6, "eighth": 7, "8th": 7,
    "ninth": 8, "9th": 8, "tenth": 9, "10th": 9,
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
    # When the mailbox/collection has more items than ``items`` (pagination).
    total_count: int | None = None
    schema_version: int = SCHEMA_VERSION

    @property
    def count(self) -> int:
        return len(self.items or [])

    @property
    def shown_count(self) -> int:
        return self.count

    def sufficient_for_analysis(self) -> bool:
        return self.count > 0


# In-process counters for rollout observability (PR7). Process-local; reset in
# tests via ``reset_routing_metrics``. Ops can scrape logs for ``metrics=`` lines
# or call ``routing_metrics_snapshot`` from a health/debug endpoint later.
_ROUTING_METRICS: dict[str, int] = {
    "context_reuse": 0,
    "clarification": 0,
    "correction": 0,
    "shadow_disagree": 0,
    "stale_block": 0,
    "passthrough": 0,
    "failure_soft": 0,
}


def reset_routing_metrics() -> None:
    for k in _ROUTING_METRICS:
        _ROUTING_METRICS[k] = 0


def routing_metrics_snapshot() -> dict[str, int]:
    return dict(_ROUTING_METRICS)


def record_routing_metric(name: str, n: int = 1) -> None:
    if name not in _ROUTING_METRICS:
        _ROUTING_METRICS[name] = 0
    _ROUTING_METRICS[name] += n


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
    shadow_mode: bool = False

    def log(self) -> dict[str, Any]:
        payload = asdict(self)
        try:
            log.info(
                "tool_decision %s",
                json.dumps(payload, default=str, separators=(",", ":")),
            )
        except Exception:  # noqa: BLE001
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


def _emit_decision(decision: ToolDecision, metric: str | None = None) -> dict:
    """Log a ToolDecision and optionally bump one routing metric."""
    if metric:
        record_routing_metric(metric)
    payload = decision.log()
    try:
        log.info(
            "context_routing_metrics %s",
            json.dumps(_ROUTING_METRICS, separators=(",", ":")),
        )
    except Exception:  # noqa: BLE001
        pass
    return payload


def _config_bool(config: dict | Any | None, key: str, default: bool) -> bool:
    if config is None:
        return default
    getter = getattr(config, "get", None)
    if callable(getter):
        val = getter(key, default)
    else:
        val = getattr(config, key, default)
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes", "on")
    if val is None:
        return default
    return bool(val)


def flag_enabled(config: dict | Any | None) -> bool:
    """True when V2 short-circuits should run. Accepts Flask config mapping or
    anything with ``.get``; missing key defaults to True (flag default)."""
    return _config_bool(config, "CONTEXT_AWARE_TOOL_ROUTING_V2", True)


def shadow_enabled(config: dict | Any | None) -> bool:
    """When true, classify + log V2 decisions but do not short-circuit execution.
    Safe for parallel shadow evaluation against the legacy router."""
    return _config_bool(config, "CONTEXT_ROUTING_SHADOW", False)


def result_set_ttl_seconds(config: dict | Any | None = None) -> int:
    if config is None:
        return DEFAULT_RESULT_SET_TTL_SECONDS
    getter = getattr(config, "get", None)
    if callable(getter):
        val = getter("CONTEXT_RESULT_SET_TTL_SECONDS", DEFAULT_RESULT_SET_TTL_SECONDS)
    else:
        val = getattr(
            config, "CONTEXT_RESULT_SET_TTL_SECONDS", DEFAULT_RESULT_SET_TTL_SECONDS,
        )
    try:
        return max(60, int(val))
    except (TypeError, ValueError):
        return DEFAULT_RESULT_SET_TTL_SECONDS


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts or not isinstance(ts, str):
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def is_stale(
    created_at: str | None,
    *,
    ttl_seconds: int = DEFAULT_RESULT_SET_TTL_SECONDS,
    now: datetime | None = None,
) -> bool:
    """True when a result set is older than TTL. Missing timestamps → not stale
    (legacy blobs stay usable for analysis)."""
    dt = _parse_iso(created_at)
    if dt is None:
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    ref = now or datetime.now(timezone.utc)
    return ref - dt > timedelta(seconds=ttl_seconds)


def allow_mutation_on_result_set(
    created_at: str | None,
    *,
    ttl_seconds: int = DEFAULT_RESULT_SET_TTL_SECONDS,
) -> bool:
    """Destructive actions must not use stale caches without revalidation."""
    return not is_stale(created_at, ttl_seconds=ttl_seconds)


def evict_stale_recent(
    recent: list[dict],
    *,
    ttl_seconds: int = DEFAULT_RESULT_SET_TTL_SECONDS,
    max_recent: int = DEFAULT_MAX_RECENT_RESULT_SETS,
) -> list[dict]:
    kept = [
        r for r in recent
        if isinstance(r, dict) and not is_stale(r.get("created_at"), ttl_seconds=ttl_seconds)
    ]
    return kept[:max_recent]


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_item_list(raw: Any) -> list[dict]:
    """Coerce a result-list field; drop non-dicts (malformed payloads)."""
    if not isinstance(raw, list):
        return []
    return [x for x in raw if isinstance(x, dict)]


def build_email_result_set(email_context: dict | None) -> ActiveResultSet | None:
    """Adapt ``Conversation.email_context`` into an ActiveResultSet.

    Falls back to the newest ``recent_result_sets`` entry when the active list
    is empty (correction / \"go back to the emails\").
    """
    if not isinstance(email_context, dict):
        return None
    items = _safe_item_list(email_context.get("results"))
    nested = email_context.get("active_result_set") if isinstance(
        email_context.get("active_result_set"), dict,
    ) else {}
    if not items:
        # Prefer nested v2 blob if present without legacy results.
        items = _safe_item_list(nested.get("items"))
    recent_src: dict | None = None
    if not items:
        for recent in (email_context.get("recent_result_sets") or []):
            if not isinstance(recent, dict):
                continue
            cand = _safe_item_list(recent.get("items") or recent.get("results"))
            if cand:
                items = cand
                recent_src = recent
                break
    if not items:
        return None
    meta = recent_src or nested
    total = meta.get("total_count")
    if total is None:
        total = email_context.get("total_count")
    try:
        total_i = int(total) if total is not None else None
    except (TypeError, ValueError):
        total_i = None
    try:
        schema_v = int(
            email_context.get("schema_version") or meta.get("schema_version") or 1,
        )
    except (TypeError, ValueError):
        schema_v = 1
    return ActiveResultSet(
        id=str(meta.get("id") or email_context.get("result_set_id") or "email-active"),
        source="gmail",
        kind="email_list",
        items=items,
        query=meta.get("query") or email_context.get("query"),
        filters=meta.get("filters") or email_context.get("filters"),
        created_at=meta.get("created_at") or email_context.get("created_at"),
        last_referenced_at=meta.get("last_referenced_at") or email_context.get("last_referenced_at"),
        complete=bool(meta.get("complete", email_context.get("complete", False))),
        page_token=meta.get("page_token") or email_context.get("page_token"),
        total_count=total_i,
        schema_version=schema_v,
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
        created_at=calendar_context.get("created_at"),
        complete=True,
        total_count=len(items),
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
        total_count=len(items),
    )


def build_tasks_result_set(calendar_context: dict | None) -> ActiveResultSet | None:
    """Adapt task list memory from calendar_context / state.

    Accepts ``last_incomplete_tasks`` (collect_service bulk-complete path) or
    legacy ``last_task_results``.
    """
    if not calendar_context:
        return None
    raw = (
        calendar_context.get("last_incomplete_tasks")
        or calendar_context.get("last_task_results")
        or []
    )
    items = [x for x in raw if isinstance(x, dict) and x.get("id")]
    if not items:
        return None
    return ActiveResultSet(
        id=str(calendar_context.get("tasks_result_set_id") or "tasks-active"),
        source="tasks",
        kind="task_list",
        items=items,
        complete=True,
        total_count=len(items),
        created_at=calendar_context.get("tasks_created_at"),
    )


def enrich_email_context(
    results: list[dict],
    *,
    query: str | None = None,
    complete: bool = False,
    page_token: str | None = None,
    prior: dict | None = None,
    max_recent: int = DEFAULT_MAX_RECENT_RESULT_SETS,
    total_count: int | None = None,
    ttl_seconds: int = DEFAULT_RESULT_SET_TTL_SECONDS,
) -> dict:
    """Build a backward-compatible email_context blob with schema_version 2."""
    now = _utcnow_iso()
    rs_id = f"email-{uuid.uuid4().hex[:10]}"
    shown = len(results or [])
    if total_count is None:
        total_count = shown
    try:
        total_count = int(total_count)
    except (TypeError, ValueError):
        total_count = shown
    # Incomplete when more exist than shown or a page token remains.
    if page_token or (total_count is not None and total_count > shown):
        complete = False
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
        "total_count": total_count,
        "shown_count": shown,
        "schema_version": SCHEMA_VERSION,
    }
    recent = list((prior or {}).get("recent_result_sets") or [])
    old_active = (prior or {}).get("active_result_set")
    if old_active and old_active.get("items"):
        recent.insert(0, old_active)
    recent = evict_stale_recent(recent, ttl_seconds=ttl_seconds, max_recent=max_recent)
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
        "total_count": total_count,
        "shown_count": shown,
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
    tasks_rs: ActiveResultSet | None = None,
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
        or (tasks_rs and tasks_rs.sufficient_for_analysis())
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

    # Show-more is retrieval (needs page token / connector), not analysis.
    if has_any and _SHOW_MORE_RE.search(low):
        d = ToolDecision(
            follow_up_kind="retrieval",
            active_source=active_source or "gmail",
            reason="pagination_show_more",
            reuse_context=False,
            selected_tool="gmail_search_messages",
        )
        return "retrieval", d

    # Analytical over an existing set — must beat retrieval keyword overlaps
    # ("which emails…" would also look like retrieval).
    if has_any and _ANALYSIS_RE.search(low):
        source = _prefer_source_for_analysis(
            text, active_source, email_rs, calendar_rs, contacts_rs, tasks_rs,
        )
        rs = _rs_for_source(source, email_rs, calendar_rs, contacts_rs, tasks_rs)
        d = ToolDecision(
            follow_up_kind="analysis",
            active_source=source,
            result_set_id=rs.id if rs else None,
            reason="analyze_active_results_without_search",
            reuse_context=True,
            selected_tool=None,
        )
        return "analysis", d

    if has_any and _REFINEMENT_RE.search(low) and not _RETRIEVAL_RE.search(low):
        d = ToolDecision(
            follow_up_kind="refinement",
            active_source=active_source or "gmail",
            reason="refine_active_results_in_memory",
            reuse_context=True,
        )
        return "refinement", d

    # Sender attribute selection ("open the one from Natalie") — but not a
    # fresh plural search ("Show emails from Natalie" / "Find messages from X").
    if (
        has_any and email_rs and extract_sender_hint(text)
        and not re.search(
            r"\b(?:show|list|find|search|get|fetch)\s+"
            r"(?:(?:my|the|all|unread|recent)\s+)*"
            r"(?:emails?|mails?|messages?)\s+from\b",
            low,
        )
    ):
        d = ToolDecision(
            follow_up_kind="selection",
            active_source="gmail",
            result_set_id=email_rs.id,
            reason="select_by_sender_from_active",
            reuse_context=True,
        )
        return "selection", d

    if has_any and _SELECTION_RE.search(low) and not _RETRIEVAL_RE.search(low):
        source = active_source or _prefer_source_for_analysis(
            text, active_source, email_rs, calendar_rs, contacts_rs, tasks_rs,
        )
        rs = _rs_for_source(source, email_rs, calendar_rs, contacts_rs, tasks_rs)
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
        rs = _rs_for_source(source, email_rs, calendar_rs, contacts_rs, tasks_rs)
        d = ToolDecision(
            follow_up_kind="inspection",
            active_source=source,
            result_set_id=rs.id if rs else None,
            reason="inspect_selected_or_newest",
            reuse_context=True,
        )
        return "inspection", d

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


def extract_sender_hint(message: str) -> str | None:
    """Extract a sender name/hint from phrases like 'open the one from Natalie'."""
    text = (message or "").strip()
    m = _SENDER_SELECT_RE.search(text)
    if m:
        hint = (m.group("sender") or m.group("sender2") or "").strip()
        hint = re.sub(r"[?.!,]+$", "", hint).strip()
        if hint and len(hint) >= 2:
            return hint
    # Looser: "from <Name>" when combined with open/read/show
    m2 = re.search(
        r"\b(?:open|read|show|summar(?:y|ise|ize))\b.+\bfrom\s+(.+)$",
        text, re.I,
    )
    if m2:
        hint = re.sub(r"[?.!,]+$", "", m2.group(1)).strip()
        if hint and len(hint) >= 2 and len(hint.split()) <= 4:
            return hint
    return None


def resolve_emails_by_sender(
    message: str, rs: ActiveResultSet | None,
) -> tuple[list[dict], str | None]:
    """Match active email items by sender hint. Returns (matches, hint)."""
    if not rs or not rs.items:
        return [], None
    hint = extract_sender_hint(message)
    if not hint:
        return [], None
    low = hint.lower()
    matches = []
    for item in rs.items:
        frm = (item.get("from") or item.get("sender") or "").lower()
        if low in frm:
            matches.append(item)
    return matches, hint


def refine_email_result_set(
    message: str, rs: ActiveResultSet,
) -> tuple[list[dict], str]:
    """In-memory filter of the active email list. Never calls Gmail."""
    items = list(rs.items)
    low = (message or "").lower()

    def _is_automated(item: dict) -> bool:
        hay = f"{item.get('from') or ''} {item.get('subject') or ''}"
        if _NEWSLETTER_SUBJECT_RE.search(hay):
            return True
        if re.search(r"noreply|no-reply|notifications?@|bot@", hay, re.I):
            return True
        return False

    def _is_ci(item: dict) -> bool:
        hay = f"{item.get('from') or ''} {item.get('subject') or ''}"
        return bool(re.search(r"\b(ci|build failed|github|gitlab|jenkins)\b", hay, re.I))

    dropping = bool(re.search(r"\b(ignore|remove|hide|without|exclude)\b", low))
    want_human = bool(re.search(r"\b(human|people|person|from people)\b", low))
    mentions_ci = bool(re.search(r"\b(ci|build|github)\b", low))
    mentions_newsletter = bool(re.search(r"\b(newsletter|promo|automated|notification)\b", low))
    want_replyish = bool(re.search(r"\b(need|might need|require).{0,12}reply\b", low))
    # "just/only the CI" → keep CI; "ignore CI" → drop CI
    keep_ci_only = mentions_ci and not dropping and bool(
        re.search(r"\b(only|just)\b", low),
    )

    filtered = items
    label = "filtered"

    if want_human:
        filtered = [i for i in items if not _is_automated(i)]
        label = "human / non-automated senders"
    elif keep_ci_only:
        filtered = [i for i in items if _is_ci(i)]
        label = "CI / build notifications"
    elif dropping and mentions_ci:
        filtered = [i for i in items if not _is_ci(i)]
        label = "without CI notifications"
    elif dropping and mentions_newsletter:
        filtered = [i for i in items if not _is_automated(i)]
        label = "without newsletters/automated"
    elif mentions_newsletter and not dropping:
        filtered = [i for i in items if not _is_automated(i)]
        label = "without newsletters/automated"
    elif want_replyish:
        filtered = [
            i for i in items
            if _email_subject_score(i)[0] >= 3 or (
                not _is_automated(i) and _email_subject_score(i)[0] >= 1
            )
        ]
        label = "possibly needing a reply (subject-only)"
    elif re.search(r"\bonly\s+show\b|\bjust\s+show\b|\bfilter\b|\bnarrow\b", low):
        return items, (
            f"I still have the {len(items)} emails already listed. "
            f"Tell me a concrete filter (e.g. human senders, CI only, no newsletters)."
        )

    n = len(filtered)
    if n == 0:
        return [], (
            f"None of the {len(items)} displayed emails match that filter "
            f"({label}). This is a filter of the shown list, not a new Gmail search."
        )
    lines = [
        f"Filtered the {len(items)} displayed emails to {n} "
        f"({label}) — not a new mailbox search:"
    ]
    for i, item in enumerate(filtered[:10], 1):
        subj = item.get("subject") or "(no subject)"
        frm = item.get("from") or "unknown sender"
        lines.append(f"{i}. {frm} — {subj}")
    if n > 10:
        lines.append(f"…and {n - 10} more.")
    return filtered, "\n".join(lines)


def _prefer_source_for_analysis(
    message: str,
    active_source: IntegrationSource | None,
    email_rs: ActiveResultSet | None,
    calendar_rs: ActiveResultSet | None,
    contacts_rs: ActiveResultSet | None,
    tasks_rs: ActiveResultSet | None = None,
) -> IntegrationSource:
    explicit = detect_explicit_source(message)
    if explicit and explicit != "unknown":
        return explicit
    # Demonstratives ("which ones", "these") → active source if set.
    if active_source in ("gmail", "calendar", "contacts", "tasks"):
        if active_source == "gmail" and email_rs:
            return "gmail"
        if active_source == "calendar" and calendar_rs:
            return "calendar"
        if active_source == "contacts" and contacts_rs:
            return "contacts"
        if active_source == "tasks" and tasks_rs:
            return "tasks"
    if email_rs and email_rs.sufficient_for_analysis():
        return "gmail"
    if calendar_rs and calendar_rs.sufficient_for_analysis():
        return "calendar"
    if contacts_rs and contacts_rs.sufficient_for_analysis():
        return "contacts"
    if tasks_rs and tasks_rs.sufficient_for_analysis():
        return "tasks"
    return active_source or "unknown"


def _rs_for_source(
    source: IntegrationSource | None,
    email_rs: ActiveResultSet | None,
    calendar_rs: ActiveResultSet | None,
    contacts_rs: ActiveResultSet | None,
    tasks_rs: ActiveResultSet | None = None,
) -> ActiveResultSet | None:
    if source == "gmail":
        return email_rs
    if source == "calendar":
        return calendar_rs
    if source == "contacts":
        return contacts_rs
    if source == "tasks":
        return tasks_rs
    return email_rs or calendar_rs or contacts_rs or tasks_rs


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
    want_classify = bool(re.search(r"classif|categor|group", low))
    want_summary = bool(re.search(r"summar(?:y|ise|ize)|short\s+summary", low))
    wants_all = bool(_ALL_COLLECTION_RE.search(low))

    n = len(items)
    total = rs.total_count if rs.total_count is not None else n
    subset_note = ""
    if not rs.complete or (total is not None and total > n):
        if wants_all and total > n:
            subset_note = (
                f" I only have {n} of approximately {total} unread/matching emails "
                f"loaded in this conversation — this is not a ranking of the full "
                f"collection. Ask me to show more if you want the next page."
            )
        else:
            subset_note = (
                f" I'm ranking the {n} emails currently shown"
                f"{f' of ~{total}' if total and total > n else ''}"
                f" — not necessarily your full mailbox."
            )

    if want_summary and not want_classify:
        lines = [
            f"Short summary of the {n} emails in this conversation"
            f"{' (displayed subset)' if not rs.complete or (total and total > n) else ''}:"
            f"{subset_note}"
        ]
        for _score, _i, item, why in scored[:8]:
            subj = item.get("subject") or "(no subject)"
            frm = item.get("from") or "unknown sender"
            lines.append(f"• {frm} — {subj} ({why})")
        if n > 8:
            lines.append(f"…and {n - 8} more in the listed set.")
        return "\n".join(lines)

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
        f"{' (displayed subset)' if not rs.complete or (total and total > n) else ''}, "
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


def analyze_tasks_result_set(message: str, rs: ActiveResultSet) -> str:
    """List / prioritise cached tasks without a new tasks search."""
    items = list(rs.items)
    n = len(items)
    low = (message or "").lower()
    idx = selected_index(message, n)
    if idx is not None:
        t = items[idx]
        title = t.get("title") or t.get("summary") or t.get("name") or "(untitled task)"
        return f"That's task #{idx + 1} in the list: {title}."
    lines = [f"From the {n} tasks already listed in this conversation:"]
    for i, t in enumerate(items[:10], 1):
        title = t.get("title") or t.get("summary") or t.get("name") or "(untitled)"
        due = t.get("due") or t.get("dueDate") or ""
        lines.append(f"{i}. {title}" + (f" — due {due}" if due else ""))
    if re.search(r"priorit|important|first", low):
        lines.append(
            "I don't have richer priority metadata here; order above matches the cached list."
        )
    return "\n".join(lines)


def select_by_sender(message: str, rs: ActiveResultSet | None) -> list[dict]:
    """Compatibility wrapper: emails matching a sender hint in ``message``."""
    matches, _hint = resolve_emails_by_sender(message, rs)
    return matches


def requested_ordinal_out_of_range(message: str, shown: int) -> int | None:
    """If the user asked for ordinal N beyond ``shown``, return N (1-based)."""
    if shown <= 0:
        return None
    low = (message or "").lower()
    for word, idx in _ORDINAL_INDEX.items():
        if re.search(rf"\b{re.escape(word)}\b", low) and idx >= shown:
            return idx + 1
    m = re.search(r"\b(?:number\s+|#\s*)?(\d{1,2})(?:st|nd|rd|th)?\b", low)
    if m:
        n = int(m.group(1))
        if n > shown:
            return n
    return None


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
        if _CALENDAR_SOURCE_RE.search(message or "") and _EMAIL_SOURCE_RE.search(message or ""):
            return False
        if re.search(r"\b(calendar|linkedin)\b", message or "", re.I) and not _EMAIL_SOURCE_RE.search(
            message or "",
        ):
            return False
        return True
    return False


def needs_action_clarification(
    message: str,
    rs: ActiveResultSet | None,
) -> bool:
    """True when an action uses a pronoun/plural without a unique target."""
    if not rs or not _AMBIGUOUS_ACTION_RE.search(message or ""):
        return False
    # Single-item list can bind "it" / "her" safely.
    if rs.count == 1:
        return False
    if selected_index(message, rs.count) is not None:
        return False
    matches, _hint = resolve_emails_by_sender(message, rs) if rs.source == "gmail" else ([], None)
    if len(matches) == 1:
        return False
    return True


def detect_cross_source_workflow(
    message: str,
    *,
    active_source: IntegrationSource | None,
) -> str | None:
    """Return a workflow id for explicit cross-integration asks, else None."""
    if not _CROSS_SOURCE_WORKFLOW_RE.search(message or ""):
        return None
    low = message or ""
    if active_source == "calendar" and re.search(
        r"\b(?:email|mail|message)\s+(?:the\s+)?(?:attendees?|guests?)", low, re.I,
    ):
        return "calendar_to_email_attendees"
    if active_source in (None, "gmail") and (
        _EMAIL_SOURCE_RE.search(low) or re.search(r"\bdeadline\b", low, re.I)
        or re.search(r"\bcalendar\b", low, re.I)
    ):
        return "email_to_calendar_deadline"
    if active_source == "gmail":
        return "email_to_calendar_deadline"
    if active_source == "calendar":
        return "calendar_to_email_attendees"
    return "cross_source_unspecified"


def restore_recent_email_context(email_context: dict | None) -> dict | None:
    """Rebuild email_context from the newest recent_result_sets entry (correction)."""
    if not isinstance(email_context, dict):
        return None
    for entry in email_context.get("recent_result_sets") or []:
        if not isinstance(entry, dict):
            continue
        items = _safe_item_list(entry.get("items") or entry.get("results"))
        if not items:
            continue
        if entry.get("source") not in (None, "gmail"):
            continue
        return enrich_email_context(
            items,
            query=entry.get("query"),
            complete=bool(entry.get("complete", False)),
            page_token=entry.get("page_token"),
            total_count=entry.get("total_count"),
            prior=email_context,
        )
    return None


def ambiguous_action_without_selection(message: str) -> bool:
    """True for pronoun/plural actions that need clarification (reply to her)."""
    return bool(_AMBIGUOUS_ACTION_RE.search(message or ""))


def is_cross_source_workflow(message: str) -> bool:
    """Explicit email↔calendar/contact workflows that need a clarified plan."""
    return bool(_CROSS_SOURCE_WORKFLOW_RE.search(message or ""))


def _clarify_envelope(
    message: str, decision: ToolDecision, **extra,
) -> dict:
    decision.reason = (decision.reason or "") + "|clarify"
    out = {
        "matched": False,
        "reply": "context_clarify",
        "message": message,
        "tool_decision": _emit_decision(decision, "clarification"),
    }
    out.update(extra)
    return out


def try_context_short_circuit(
    message: str,
    *,
    config: dict | Any | None,
    email_context: dict | None,
    calendar_context: dict | None,
) -> dict | None:
    """If V2 applies and can answer from active results, return a collect-style
    envelope. Otherwise None (caller continues normal routing).

    When ``CONTEXT_ROUTING_SHADOW`` is on and V2 execution is off, classify +
    log decisions without short-circuiting. When both flags are on, V2
    short-circuits as usual (shadow alone is for legacy-authoritative deploys).

    Never raises — malformed payloads / unexpected errors soft-fail to None
    (``failure_soft`` metric) so collect keeps the legacy path.
    """
    try:
        return _try_context_short_circuit_inner(
            message,
            config=config,
            email_context=email_context,
            calendar_context=calendar_context,
        )
    except Exception:  # noqa: BLE001
        record_routing_metric("failure_soft")
        try:
            log.exception("context_routing_v2 short-circuit failed; falling through")
        except Exception:  # noqa: BLE001
            pass
        return None


def _try_context_short_circuit_inner(
    message: str,
    *,
    config: dict | Any | None,
    email_context: dict | None,
    calendar_context: dict | None,
) -> dict | None:
    v2_on = flag_enabled(config)
    shadow_on = shadow_enabled(config)
    if not v2_on and not shadow_on:
        return None

    # Malformed legacy blobs must not crash — treat as empty.
    if email_context is not None and not isinstance(email_context, dict):
        email_context = None
    if calendar_context is not None and not isinstance(calendar_context, dict):
        calendar_context = None

    email_rs = build_email_result_set(email_context)
    calendar_rs = build_calendar_result_set(calendar_context)
    contacts_rs = build_contacts_result_set(calendar_context)
    tasks_rs = build_tasks_result_set(calendar_context)

    active_source: IntegrationSource | None = None
    if email_context and email_context.get("active_source"):
        active_source = email_context.get("active_source")  # type: ignore[assignment]
    elif email_rs:
        active_source = "gmail"
    elif calendar_context and calendar_context.get("active_event"):
        active_source = "calendar"
    elif contacts_rs:
        active_source = "contacts"
    elif tasks_rs:
        active_source = "tasks"
    elif calendar_rs:
        active_source = "calendar"

    kind, decision = classify_follow_up(
        message,
        email_rs=email_rs,
        calendar_rs=calendar_rs,
        contacts_rs=contacts_rs,
        tasks_rs=tasks_rs,
        active_source=active_source,
    )

    sender_hits = select_by_sender(message, email_rs) if email_rs else []
    if sender_hits and kind in ("new", "retrieval", "selection", "inspection"):
        kind = "selection"
        decision = ToolDecision(
            follow_up_kind="selection",
            active_source="gmail",
            result_set_id=email_rs.id if email_rs else None,
            reason="sender_select_from_active_results",
            reuse_context=True,
        )

    would_reuse = bool(
        kind in ("analysis", "correction", "selection", "refinement", "inspection")
        and (decision.reuse_context or kind == "refinement")
    )
    # Shadow-only (V2 kill-switched): log, never short-circuit.
    if shadow_on and not v2_on:
        decision.shadow_mode = True
        decision.shadow_disagree = would_reuse
        decision.reason = (decision.reason or "") + "|shadow_only"
        _emit_decision(decision, "shadow_disagree" if would_reuse else None)
        return None

    decision.shadow_mode = False
    if not v2_on:
        decision.log()
        return None

    ttl = result_set_ttl_seconds(config)

    # Cross-source workflows: clarify plan; do not invent linked entities.
    cross = detect_cross_source_workflow(
        message, active_source=decision.active_source or active_source,
    )
    if cross and (email_rs or calendar_rs):
        return _clarify_envelope(
            "I can help link that across email and calendar, but I need a "
            "clearer target — which email/event, and what should I schedule "
            "or send? (I won't invent a deadline or invite list.)",
            decision,
            cross_source_workflow=cross,
        )

    # Pronoun/plural actions without a resolved pick → ask when >1 items.
    # A single-item set binds uniquely (passthrough / stale checks below).
    primary_rs = email_rs or calendar_rs or tasks_rs
    if (
        ambiguous_action_without_selection(message)
        and primary_rs
        and primary_rs.count > 1
        and not sender_hits
        and selected_index(message, primary_rs.count) is None
    ):
        n = primary_rs.count
        source = decision.active_source or active_source or "gmail"
        label = {
            "gmail": "emails",
            "calendar": "events",
            "contacts": "contacts",
            "tasks": "tasks",
        }.get(source, "items")
        return _clarify_envelope(
            f"Which of the {n} {label} should I act on? "
            "Say an ordinal (\"the second one\"), a name/sender, or paste the subject.",
            decision,
        )

    if email_rs and _SHOW_MORE_RE.search(message or ""):
        total_bit = (
            f" (about {email_rs.total_count} matched overall)"
            if email_rs.total_count and email_rs.total_count > email_rs.count
            else ""
        )
        if email_rs.page_token:
            return {
                "matched": False,
                "reply": "email_show_more",
                "message": (
                    f"I have {email_rs.count} emails loaded{total_bit}. "
                    "Ask me to search your unread/inbox again to fetch the next page — "
                    "I will not invent items beyond the current list."
                ),
                "page_token": email_rs.page_token,
                "tool_decision": _emit_decision(decision, "context_reuse"),
            }
        return {
            "matched": False,
            "reply": "email_show_more",
            "message": (
                f"I only have the {email_rs.count} emails already shown in this conversation"
                f"{total_bit}, and there is no further page token stored. "
                "Ask for a fresh search if you need more."
            ),
            "tool_decision": _emit_decision(decision, "context_reuse"),
        }

    if kind == "refinement" and email_rs:
        filtered, text = refine_email_result_set(message, email_rs)
        decision.reuse_context = True
        decision.reason = "in_memory_email_refinement"
        return {
            "matched": False,
            "reply": "email_refinement",
            "message": text,
            "refined_emails": filtered,
            "refined_email_context": {
                "results": filtered,
                "total_count": len(filtered),
                "complete": True,
                "query": email_rs.query,
            },
            "tool_decision": _emit_decision(decision, "context_reuse"),
        }

    if kind == "correction":
        target = decision.active_source or detect_explicit_source(message) or "gmail"
        restored_email_ctx = None
        if target == "gmail" and not email_rs:
            restored_email_ctx = restore_recent_email_context(email_context)
            if restored_email_ctx:
                email_rs = build_email_result_set(restored_email_ctx)
        if target == "gmail" and email_rs:
            if _ANALYSIS_RE.search(message or "") or re.search(
                r"\b(emails?|mails?|messages?)\b", message or "", re.I,
            ):
                if not _ANALYSIS_RE.search(message or ""):
                    decision.reuse_context = True
                    decision.reason = (
                        "correction_restore_gmail_from_recent"
                        if restored_email_ctx
                        else "correction_restore_gmail"
                    )
                    out = {
                        "matched": False,
                        "reply": "context_correction",
                        "message": (
                            "Got it — using the email list from this conversation. "
                            "What would you like to know about those emails?"
                        ),
                        "tool_decision": _emit_decision(decision, "correction"),
                    }
                    if restored_email_ctx:
                        out["restored_email_context"] = restored_email_ctx
                    return out
                text_out = analyze_email_result_set(message, email_rs)
                out = {
                    "matched": False,
                    "reply": "email_analysis",
                    "message": text_out,
                    "tool_decision": _emit_decision(decision, "correction"),
                }
                if restored_email_ctx:
                    out["restored_email_context"] = restored_email_ctx
                return out
        if target == "calendar" and calendar_rs:
            return {
                "matched": False,
                "reply": "context_correction",
                "message": (
                    "Got it — switching back to the calendar events already listed. "
                    "What should I check about them?"
                ),
                "tool_decision": _emit_decision(decision, "correction"),
            }
        return None

    if kind == "analysis":
        source = decision.active_source or active_source
        if _LINKEDIN_RE.search(message or "") and source == "gmail":
            return {
                "matched": False,
                "reply": "context_isolation",
                "message": (
                    "I don't have a LinkedIn integration here. I can keep analysing "
                    "the emails already listed, or you can ask a new Gmail/calendar question."
                ),
                "tool_decision": _emit_decision(decision, "context_reuse"),
            }
        if source == "gmail" and email_rs:
            text_out = analyze_email_result_set(message, email_rs)
            decision.selected_tool = None
            decision.reuse_context = True
            return {
                "matched": False,
                "reply": "email_analysis",
                "message": text_out,
                "tool_decision": _emit_decision(decision, "context_reuse"),
            }
        if source == "calendar" and calendar_rs:
            text_out = analyze_calendar_result_set(message, calendar_rs)
            return {
                "matched": False,
                "reply": "calendar_analysis",
                "message": text_out,
                "tool_decision": _emit_decision(decision, "context_reuse"),
            }
        if source == "contacts" and contacts_rs:
            text_out = analyze_contacts_result_set(message, contacts_rs)
            return {
                "matched": False,
                "reply": "contacts_analysis",
                "message": text_out,
                "tool_decision": _emit_decision(decision, "context_reuse"),
            }
        if source == "tasks" and tasks_rs:
            text_out = analyze_tasks_result_set(message, tasks_rs)
            return {
                "matched": False,
                "reply": "tasks_analysis",
                "message": text_out,
                "tool_decision": _emit_decision(decision, "context_reuse"),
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
                text_out = analyze_contacts_result_set(message, contacts_rs)
                return {
                    "matched": False,
                    "reply": "contact_selection",
                    "message": text_out,
                    "selected_contact": picked,
                    "tool_decision": _emit_decision(decision, "context_reuse"),
                }
        if source == "tasks" and tasks_rs:
            picked = select_from_result_set(message, tasks_rs)
            if picked:
                decision.resolved_refs = [str(picked.get("id") or "")]
                text_out = analyze_tasks_result_set(message, tasks_rs)
                return {
                    "matched": False,
                    "reply": "task_selection",
                    "message": text_out,
                    "selected_task": picked,
                    "tool_decision": _emit_decision(decision, "context_reuse"),
                }
        if source == "gmail" and email_rs:
            oob = requested_ordinal_out_of_range(message, email_rs.count)
            if oob is not None:
                more = (
                    f" (about {email_rs.total_count} matched overall — say show more to page)."
                    if email_rs.total_count and email_rs.total_count > email_rs.count
                    else "."
                )
                return _clarify_envelope(
                    f"I only have {email_rs.count} emails shown right now, "
                    f"so there is no #{oob} in the displayed list{more}",
                    decision,
                )
            if sender_hits:
                if len(sender_hits) > 1:
                    lines = [
                        f"I found {len(sender_hits)} matching emails in the current list. "
                        "Which one did you mean?"
                    ]
                    for i, item in enumerate(sender_hits[:5], 1):
                        lines.append(
                            f"{i}. {item.get('from') or '?'} — "
                            f"{item.get('subject') or '(no subject)'}"
                        )
                    return _clarify_envelope(
                        "\n".join(lines), decision, candidates=sender_hits,
                    )
                picked = sender_hits[0]
                decision.resolved_refs = [str(picked.get("message_id") or "")]
                if re.search(r"\b(open|read|summar)\b", message or "", re.I):
                    decision.reason = "sender_select_email_defer_inspect"
                    return None
                return {
                    "matched": False,
                    "reply": "email_selection",
                    "message": (
                        f"That's the email from {picked.get('from') or 'unknown'} — "
                        f"{picked.get('subject') or '(no subject)'}."
                    ),
                    "selected_email": picked,
                    "tool_decision": _emit_decision(decision, "context_reuse"),
                }
            picked = select_from_result_set(message, email_rs)
            if picked and picked.get("message_id"):
                decision.resolved_refs = [str(picked["message_id"])]
                decision.reason = "ordinal_select_email_defer_inspect"
                if not _INSPECTION_RE.search(message or "") and not re.search(
                    r"\b(open|read|summar)\b", message or "", re.I,
                ):
                    subj = picked.get("subject") or "(no subject)"
                    frm = picked.get("from") or "unknown sender"
                    return {
                        "matched": False,
                        "reply": "email_selection",
                        "message": (
                            f"That's #{(selected_index(message, email_rs.count) or 0) + 1} "
                            f"in the list: {frm} — {subj}."
                        ),
                        "selected_email": picked,
                        "tool_decision": _emit_decision(decision, "context_reuse"),
                    }
        return None

    if kind == "action" and email_rs and not allow_mutation_on_result_set(
        email_rs.created_at, ttl_seconds=ttl,
    ):
        return {
            "matched": False,
            "reply": "context_stale",
            "message": (
                "That email list may be out of date for a destructive action. "
                "Please confirm which emails (or ask me to refresh the list) "
                "before I change anything."
            ),
            "tool_decision": _emit_decision(decision, "stale_block"),
        }

    record_routing_metric("passthrough")
    decision.log()
    return None


def is_analytical_email_follow_up(message: str, email_context: dict | None) -> bool:
    """Convenience for tests / collect_service guards."""
    rs = build_email_result_set(email_context)
    if not rs:
        return False
    kind, _d = classify_follow_up(message, email_rs=rs, active_source="gmail")
    return kind == "analysis"
