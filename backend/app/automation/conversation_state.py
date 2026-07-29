"""Typed ConversationState v1 + legacy adapters (PR2 framework).

Introduces a versioned, source-aware active-result-set model alongside the
existing ``email_context`` / ``calendar_context`` dicts. Dual-read/write is
gated by ``CONTEXT_AWARE_TOOL_ROUTING_V2`` (default off): flag off leaves the
legacy path untouched; flag on writes both stores and prefers v1 on read when
present, falling back to legacy.

Orchestration only — no connector or LLM changes. Follow-up classification
lives in ``follow_up_classifier``; this module is the typed store + adapters +
``ToolDecision`` debug logging + recentResultSets TTL.
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

log = logging.getLogger("app.automation.conversation_state")

STATE_VERSION = 1
# Bounded recent history: max sets + age. Stale sets OK for analysis; callers
# must revalidate before destructive writes.
RECENT_RESULT_SETS_MAX = 5
RECENT_RESULT_SETS_TTL = timedelta(hours=6)

Kind = Literal[
    "email_list",
    "calendar_event_list",
    "contact_list",
    "task_list",
]

EntityKind = Literal["email", "calendar_event", "contact", "task"]

# calendar_context keys that are NOT list ActiveResultSets — preserved as-is
# so dual-write round-trips active_event / lastWindow / last_person / etc.
_CALENDAR_SCALAR_KEYS = (
    "active_event",
    "last_selected_event", "last_updated_event", "last_created_event",
    "last_viewed_event", "last_person",
    "last_contact", "last_contact_results",
    "last_change",
    "last_created_task", "last_selected_task",
    "lastWindow",
    # Email → calendar link (PR6): source message preserved across create HITL.
    "source_email",
    "active_weather_location",
    "weather_clarification_resolved",
    "weather_location_ask_count",
    "weather_time_scope",
    "weather_forecast_granularity",
    "pending_location_repair",
)


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _parse_iso(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def routing_v2_enabled(config: Any | None = None) -> bool:
    """True when CONTEXT_AWARE_TOOL_ROUTING_V2 is on.

    Accepts a Flask config mapping or None (falls back to current_app when in
    an app context; otherwise False).
    """
    if config is not None:
        try:
            return bool(config.get("CONTEXT_AWARE_TOOL_ROUTING_V2", False))
        except Exception:  # noqa: BLE001
            return False
    try:
        from flask import current_app, has_app_context
        if has_app_context():
            return bool(current_app.config.get("CONTEXT_AWARE_TOOL_ROUTING_V2", False))
    except Exception:  # noqa: BLE001
        pass
    return False


@dataclass
class ConversationEntity:
    id: str
    kind: EntityKind
    source: str
    summary: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict | None) -> ConversationEntity | None:
        if not isinstance(data, dict) or not data.get("id"):
            return None
        return cls(
            id=str(data["id"]),
            kind=data.get("kind") or "email",
            source=data.get("source") or "gmail",
            summary=data.get("summary"),
            metadata=dict(data.get("metadata") or {}),
        )


@dataclass
class ActiveResultSet:
    id: str
    source: str
    kind: Kind
    items: list[ConversationEntity] = field(default_factory=list)
    query: str | None = None
    complete: bool = True
    page_token: str | None = None
    total: int | None = None
    created_at: str | None = None
    last_referenced_at: str | None = None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "source": self.source,
            "kind": self.kind,
            "items": [i.to_dict() for i in self.items],
            "query": self.query,
            "complete": self.complete,
            "pageToken": self.page_token,
            "total": self.total,
            "createdAt": self.created_at,
            "lastReferencedAt": self.last_referenced_at,
        }

    @classmethod
    def from_dict(cls, data: dict | None) -> ActiveResultSet | None:
        if not isinstance(data, dict) or not data.get("id"):
            return None
        items = [
            e for e in (
                ConversationEntity.from_dict(raw)
                for raw in (data.get("items") or [])
            ) if e is not None
        ]
        return cls(
            id=str(data["id"]),
            source=data.get("source") or "gmail",
            kind=data.get("kind") or "email_list",
            items=items,
            query=data.get("query"),
            complete=bool(data.get("complete", True)),
            page_token=data.get("pageToken") or data.get("page_token"),
            total=data.get("total"),
            created_at=data.get("createdAt") or data.get("created_at"),
            last_referenced_at=(
                data.get("lastReferencedAt") or data.get("last_referenced_at")
            ),
        )


def prune_recent_result_sets(
    sets: list[ActiveResultSet],
    *,
    now: datetime | None = None,
    max_n: int = RECENT_RESULT_SETS_MAX,
    ttl: timedelta = RECENT_RESULT_SETS_TTL,
) -> list[ActiveResultSet]:
    """Drop expired recent sets; keep at most ``max_n`` (newest first)."""
    now = now or datetime.now(timezone.utc)
    kept: list[ActiveResultSet] = []
    for rs in sets or []:
        stamp = _parse_iso(rs.last_referenced_at) or _parse_iso(rs.created_at)
        if stamp is not None:
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            if now - stamp > ttl:
                continue
        kept.append(rs)
    return kept[:max_n]


@dataclass
class PendingAction:
    """Mirrors Conversation.pending_action shape (intent/collected/asked)."""
    intent: str | None = None
    collected: dict[str, Any] = field(default_factory=dict)
    asked: list[Any] = field(default_factory=list)
    updated_at: str | None = None

    def to_dict(self) -> dict:
        out: dict[str, Any] = {
            "intent": self.intent,
            "collected": dict(self.collected or {}),
            "asked": list(self.asked or []),
        }
        if self.updated_at:
            out["updated_at"] = self.updated_at
        return out

    @classmethod
    def from_dict(cls, data: dict | None) -> PendingAction | None:
        if not isinstance(data, dict):
            return None
        return cls(
            intent=data.get("intent"),
            collected=dict(data.get("collected") or {}),
            asked=list(data.get("asked") or []),
            updated_at=data.get("updated_at"),
        )


@dataclass
class ConversationState:
    version: int = STATE_VERSION
    active_source: str | None = None
    active_result_set: ActiveResultSet | None = None
    recent_result_sets: list[ActiveResultSet] = field(default_factory=list)
    pending_action: PendingAction | None = None
    # Non-list calendar memory (active_event, lastWindow, …) for dual-write parity.
    calendar_memory: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "version": self.version,
            "activeSource": self.active_source,
            "activeResultSet": (
                self.active_result_set.to_dict() if self.active_result_set else None
            ),
            "recentResultSets": [r.to_dict() for r in self.recent_result_sets],
            "pendingAction": (
                self.pending_action.to_dict() if self.pending_action else None
            ),
            "calendarMemory": dict(self.calendar_memory or {}),
        }

    @classmethod
    def from_dict(cls, data: dict | None) -> ConversationState | None:
        if not isinstance(data, dict):
            return None
        recent = [
            r for r in (
                ActiveResultSet.from_dict(raw)
                for raw in (data.get("recentResultSets") or data.get("recent_result_sets") or [])
            ) if r is not None
        ]
        active = ActiveResultSet.from_dict(
            data.get("activeResultSet") or data.get("active_result_set"),
        )
        return cls(
            version=int(data.get("version") or STATE_VERSION),
            active_source=data.get("activeSource") or data.get("active_source"),
            active_result_set=active,
            recent_result_sets=recent,
            pending_action=PendingAction.from_dict(
                data.get("pendingAction") or data.get("pending_action"),
            ),
            calendar_memory=dict(
                data.get("calendarMemory") or data.get("calendar_memory") or {},
            ),
        )

    def result_set_by_kind(self, kind: Kind) -> ActiveResultSet | None:
        if self.active_result_set and self.active_result_set.kind == kind:
            return self.active_result_set
        for rs in self.recent_result_sets:
            if rs.kind == kind:
                return rs
        return None


@dataclass
class ToolDecision:
    """Debug-only routing decision — never surfaced to the user."""
    intent: str | None = None
    source: str | None = None
    why_tool_required: str | None = None
    active_result_set_id: str | None = None
    resolved_entity_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "intent": self.intent,
            "source": self.source,
            "whyToolRequired": self.why_tool_required,
            "activeResultSetId": self.active_result_set_id,
            "resolvedEntityIds": list(self.resolved_entity_ids or []),
        }


def log_tool_decision(decision: ToolDecision) -> None:
    """Emit a structured debug log for a routing decision. Never raises."""
    try:
        d = decision.to_dict() if isinstance(decision, ToolDecision) else dict(decision or {})
        log.debug(
            "tool_decision intent=%s source=%s why=%s activeResultSetId=%s "
            "resolvedEntityIds=%s",
            d.get("intent"),
            d.get("source"),
            d.get("whyToolRequired") or d.get("why_tool_required"),
            d.get("activeResultSetId") or d.get("active_result_set_id"),
            d.get("resolvedEntityIds") or d.get("resolved_entity_ids"),
        )
    except Exception:  # noqa: BLE001
        pass


# --- email_context ↔ ActiveResultSet(kind=email_list) ----------------------

def email_context_to_active_result_set(
    email_ctx: dict | None,
    *,
    result_set_id: str | None = None,
    created_at: str | None = None,
) -> ActiveResultSet | None:
    """Legacy ``{"results", "total"?, "query"?}`` → typed email list set."""
    if not isinstance(email_ctx, dict):
        return None
    rows = email_ctx.get("results") or []
    if not rows:
        return None
    items: list[ConversationEntity] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        mid = row.get("message_id") or row.get("id")
        if not mid:
            continue
        items.append(ConversationEntity(
            id=str(mid),
            kind="email",
            source="gmail",
            summary=row.get("subject"),
            metadata={
                k: row[k] for k in ("thread_id", "from", "date", "subject", "message_id")
                if row.get(k) is not None
            },
        ))
    if not items:
        return None
    total_i: int | None = None
    if email_ctx.get("total") is not None:
        try:
            total_i = int(email_ctx["total"])
        except (TypeError, ValueError):
            total_i = None
    # Unknown total → treat displayed set as complete (legacy payloads omit total).
    complete = True if total_i is None else total_i <= len(items)
    return ActiveResultSet(
        id=result_set_id or _new_id("ars_email"),
        source="gmail",
        kind="email_list",
        items=items,
        query=email_ctx.get("query"),
        complete=complete,
        total=total_i,
        created_at=created_at or _utcnow_iso(),
        last_referenced_at=created_at or _utcnow_iso(),
    )


def active_result_set_to_email_context(ars: ActiveResultSet | None) -> dict | None:
    """Typed email list set → legacy ``email_context`` shape."""
    if ars is None or ars.kind != "email_list" or not ars.items:
        return None
    results = []
    for ent in ars.items:
        md = ent.metadata or {}
        results.append({
            "message_id": ent.id,
            "thread_id": md.get("thread_id"),
            "subject": md.get("subject") if md.get("subject") is not None else ent.summary,
            "from": md.get("from"),
            "date": md.get("date"),
        })
    out: dict[str, Any] = {"results": results}
    if ars.total is not None:
        out["total"] = int(ars.total)
    if ars.query:
        out["query"] = ars.query
    return out


# --- calendar_context last_search_results ↔ calendar_event_list ------------

def calendar_search_to_active_result_set(
    calendar_ctx: dict | None,
    *,
    result_set_id: str | None = None,
    created_at: str | None = None,
) -> ActiveResultSet | None:
    """``last_search_results`` → typed calendar event list set."""
    if not isinstance(calendar_ctx, dict):
        return None
    rows = calendar_ctx.get("last_search_results") or []
    if not rows:
        return None
    items: list[ConversationEntity] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        eid = row.get("id") or row.get("event_id")
        if not eid:
            continue
        items.append(ConversationEntity(
            id=str(eid),
            kind="calendar_event",
            source=row.get("provider") or row.get("connector") or "calendar",
            summary=row.get("summary") or row.get("title"),
            metadata=dict(row),
        ))
    if not items:
        return None
    return ActiveResultSet(
        id=result_set_id or _new_id("ars_cal"),
        source="calendar",
        kind="calendar_event_list",
        items=items,
        complete=True,
        total=len(items),
        created_at=created_at or _utcnow_iso(),
        last_referenced_at=created_at or _utcnow_iso(),
    )


def active_result_set_to_calendar_search(ars: ActiveResultSet | None) -> list[dict]:
    """Typed calendar list → ``last_search_results`` rows."""
    if ars is None or ars.kind != "calendar_event_list":
        return []
    out = []
    for ent in ars.items:
        row = dict(ent.metadata or {})
        row.setdefault("id", ent.id)
        if ent.summary and not row.get("summary"):
            row["summary"] = ent.summary
        out.append(row)
    return out


# --- last_incomplete_tasks ↔ task_list -------------------------------------

def incomplete_tasks_to_active_result_set(
    calendar_ctx: dict | None,
    *,
    result_set_id: str | None = None,
    created_at: str | None = None,
) -> ActiveResultSet | None:
    """``last_incomplete_tasks`` → typed task list set."""
    if not isinstance(calendar_ctx, dict):
        return None
    rows = calendar_ctx.get("last_incomplete_tasks") or []
    if not rows:
        return None
    items: list[ConversationEntity] = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        items.append(ConversationEntity(
            id=str(row["id"]),
            kind="task",
            source=row.get("service") or "tasks",
            summary=row.get("title"),
            metadata=dict(row),
        ))
    if not items:
        return None
    return ActiveResultSet(
        id=result_set_id or _new_id("ars_task"),
        source="tasks",
        kind="task_list",
        items=items,
        complete=True,
        total=len(items),
        created_at=created_at or _utcnow_iso(),
        last_referenced_at=created_at or _utcnow_iso(),
    )


def active_result_set_to_incomplete_tasks(ars: ActiveResultSet | None) -> list[dict]:
    """Typed task list → ``last_incomplete_tasks`` rows."""
    if ars is None or ars.kind != "task_list":
        return []
    out = []
    for ent in ars.items:
        row = dict(ent.metadata or {})
        row.setdefault("id", ent.id)
        if ent.summary and not row.get("title"):
            row["title"] = ent.summary
        out.append(row)
    return out


# --- last_contact_results ↔ contact_list -----------------------------------

def contact_results_to_active_result_set(
    calendar_ctx: dict | None,
    *,
    result_set_id: str | None = None,
    created_at: str | None = None,
) -> ActiveResultSet | None:
    """``last_contact_results`` → typed contact list set."""
    if not isinstance(calendar_ctx, dict):
        return None
    rows = calendar_ctx.get("last_contact_results") or []
    if not rows:
        # Single last_contact still forms a one-item set for follow-ups.
        one = calendar_ctx.get("last_contact")
        rows = [one] if isinstance(one, dict) and one.get("id") else []
    if not rows:
        return None
    items: list[ConversationEntity] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        cid = row.get("id") or row.get("resourceName") or row.get("email")
        if not cid:
            continue
        items.append(ConversationEntity(
            id=str(cid),
            kind="contact",
            source=row.get("source") or "contacts",
            summary=row.get("display_name") or row.get("name") or row.get("email"),
            metadata=dict(row),
        ))
    if not items:
        return None
    return ActiveResultSet(
        id=result_set_id or _new_id("ars_contact"),
        source="contacts",
        kind="contact_list",
        items=items,
        complete=True,
        total=len(items),
        created_at=created_at or _utcnow_iso(),
        last_referenced_at=created_at or _utcnow_iso(),
    )


def active_result_set_to_contact_results(ars: ActiveResultSet | None) -> list[dict]:
    if ars is None or ars.kind != "contact_list":
        return []
    out = []
    for ent in ars.items:
        row = dict(ent.metadata or {})
        row.setdefault("id", ent.id)
        if ent.summary and not row.get("display_name") and not row.get("name"):
            row["display_name"] = ent.summary
        out.append(row)
    return out


def contact_ambiguity_message(contacts: list[dict], name_hint: str | None = None) -> str:
    """Clarification when multiple contacts match (e.g. several Prakash)."""
    label = (name_hint or "that name").strip() or "that name"
    if not contacts:
        return f"I couldn't find a contact matching {label}. What's their email?"
    if len(contacts) == 1:
        c = contacts[0]
        nm = c.get("display_name") or c.get("name") or c.get("email") or "that contact"
        return f"Did you mean {nm}?"
    lines = []
    for i, c in enumerate(contacts[:5], 1):
        nm = c.get("display_name") or c.get("name") or "Unknown"
        em = c.get("email") or (c.get("emails") or [None])[0] or ""
        lines.append(f"{i}. {nm}" + (f" <{em}>" if em else ""))
    return (
        f"I found a few contacts matching {label} — which one did you mean?\n"
        + "\n".join(lines)
    )


def calendar_memory_scalars(calendar_ctx: dict | None) -> dict:
    """Non-list calendar_context slots preserved across dual-write."""
    if not isinstance(calendar_ctx, dict):
        return {}
    return {k: calendar_ctx[k] for k in _CALENDAR_SCALAR_KEYS if calendar_ctx.get(k)}


def build_state_from_legacy(
    *,
    email_ctx: dict | None = None,
    calendar_ctx: dict | None = None,
    pending_action: dict | None = None,
    existing: ConversationState | None = None,
) -> ConversationState:
    """Compose ConversationState from legacy fields (and optional prior v1).

    Prefer existing ActiveResultSet ids when the same kind is still present so
    dual-write doesn't churn ids on every remember.
    """
    state = existing or ConversationState()
    now = _utcnow_iso()

    email_ars = email_context_to_active_result_set(
        email_ctx,
        result_set_id=(
            state.result_set_by_kind("email_list").id
            if state.result_set_by_kind("email_list") else None
        ),
        created_at=now,
    )
    cal_ars = calendar_search_to_active_result_set(
        calendar_ctx,
        result_set_id=(
            state.result_set_by_kind("calendar_event_list").id
            if state.result_set_by_kind("calendar_event_list") else None
        ),
        created_at=now,
    )
    task_ars = incomplete_tasks_to_active_result_set(
        calendar_ctx,
        result_set_id=(
            state.result_set_by_kind("task_list").id
            if state.result_set_by_kind("task_list") else None
        ),
        created_at=now,
    )
    contact_ars = contact_results_to_active_result_set(
        calendar_ctx,
        result_set_id=(
            state.result_set_by_kind("contact_list").id
            if state.result_set_by_kind("contact_list") else None
        ),
        created_at=now,
    )

    # Active = most recently written list; prefer email when both updated this turn.
    active = email_ars or cal_ars or task_ars or contact_ars or state.active_result_set
    recent: list[ActiveResultSet] = []
    for candidate in (email_ars, cal_ars, task_ars, contact_ars):
        if candidate and (active is None or candidate.id != active.id):
            recent.append(candidate)
    # Keep prior recent sets of other kinds not rebuilt this turn.
    kept_kinds = {r.kind for r in recent}
    if active:
        kept_kinds.add(active.kind)
    for prior in state.recent_result_sets:
        if prior.kind not in kept_kinds:
            recent.append(prior)
            kept_kinds.add(prior.kind)

    if email_ars:
        active_source = "gmail"
    elif cal_ars:
        active_source = "calendar"
    elif task_ars:
        active_source = "tasks"
    elif contact_ars:
        active_source = "contacts"
    else:
        active_source = state.active_source

    return ConversationState(
        version=STATE_VERSION,
        active_source=active_source,
        active_result_set=active,
        recent_result_sets=prune_recent_result_sets(recent),
        pending_action=(
            PendingAction.from_dict(pending_action)
            if pending_action is not None else state.pending_action
        ),
        calendar_memory=(
            calendar_memory_scalars(calendar_ctx)
            if calendar_ctx is not None else dict(state.calendar_memory or {})
        ),
    )


def email_context_from_state(state: ConversationState | None) -> dict | None:
    if state is None:
        return None
    return active_result_set_to_email_context(state.result_set_by_kind("email_list"))


def calendar_context_from_state(state: ConversationState | None) -> dict | None:
    """Rebuild a calendar_context-compatible dict from v1 (lists + scalars)."""
    if state is None:
        return None
    out = dict(state.calendar_memory or {})
    cal = state.result_set_by_kind("calendar_event_list")
    if cal:
        out["last_search_results"] = active_result_set_to_calendar_search(cal)
    tasks = state.result_set_by_kind("task_list")
    if tasks:
        out["last_incomplete_tasks"] = active_result_set_to_incomplete_tasks(tasks)
    contacts = state.result_set_by_kind("contact_list")
    if contacts:
        out["last_contact_results"] = active_result_set_to_contact_results(contacts)
    return out or None
