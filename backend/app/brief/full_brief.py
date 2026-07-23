"""The full Daily Brief (Epic E3) — ``GET /api/brief``.

Assembles the personalised, whole-day overview: greeting, calendar, tasks,
reminders, important (read-only) email, weather, travel, a summary, and
data-driven suggestions. It is the orchestration layer over the section builders
(``app/brief/sections/*``) and the existing weather/travel/greeting logic in
``brief_service`` — there is deliberately no duplicated fetch logic here.

Design guarantees the endpoint depends on:
- **Resilient**: every section is best-effort. A provider that errors or times
  out yields an empty/null section and is logged; the brief still returns 200
  with valid JSON. One slow upstream never blocks the rest.
- **Concurrent**: independent sections (calendar, weather, tasks, email,
  reminders) fan out on a thread pool with a hard per-section wall-clock budget
  (``BRIEF_SECTION_TIMEOUT_SECONDS``); travel depends on the calendar result and
  runs once events are in.
- **Cache discipline**: weather + travel reuse ``brief_service``'s per-user/day
  cache; calendar, tasks, and (unread) email are always fetched fresh.
- **PII-safe logging**: only section names, counts, timings, and outcomes are
  logged — never subjects, senders, addresses, tokens, or message contents.

Flask-light: the timezone is passed in (not read from ``current_app``) so the
core is unit-testable, but section fan-out needs an app context per worker
thread, which the orchestrator captures from the caller.
"""
from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from datetime import datetime, timedelta, timezone

from flask import current_app, has_app_context

from app.brief import brief_service
from app.brief.sections import (
    calendar_section,
    email_section,
    reminders_section,
    summary_section,
    tasks_section,
)
from app.brief.templates import build_brief_greeting
from app.calendar import calendar_aggregator

log = logging.getLogger(__name__)

# Envelope keys, in the order the spec lists them. Kept as a constant so the API
# and tests can assert the contract is stable.
#
# `topSuggestion` (Epic E4 — Generic Suggestion Engine) is purely additive:
# every field above it is E3's original, unchanged envelope. It's computed the
# same resilient way every other section is (see `_top_suggestion` below) --
# any failure/timeout degrades to `null`, never blocks or fails the brief.
ENVELOPE_KEYS = (
    "date", "greeting", "weather", "travel", "calendar",
    "tasks", "reminders", "importantEmails", "summary", "suggestions",
    "topSuggestion",
)


def _today_events(user, target, tz) -> list[dict]:
    """Unified events fetched for ``target`` and filtered to that local day."""
    start_iso = datetime.combine(target, datetime.min.time(), tz).isoformat()
    end_iso = datetime.combine(target + timedelta(days=1), datetime.min.time(), tz).isoformat()
    events = calendar_aggregator.get_unified_events(user, start_iso, end_iso)
    todays = [e for e in events if brief_service._local_date(e.get("start_time"), tz) == target]
    todays.sort(key=lambda e: e.get("start_time") or "")
    return todays


def _run_jobs(app, jobs: dict, timeout: float, parallel: bool) -> dict:
    """Run ``{name: thunk}`` and return ``{name: result}``.

    Each thunk runs inside an app context and is wrapped so any exception or
    timeout maps to ``None`` (the caller applies a per-section default). With a
    shared deadline the total wait is bounded to ~``timeout`` regardless of how
    many sections hang.
    """
    # Sequential escape hatch only — note a single-job wave still goes through the
    # pool below so it keeps its per-section timeout (travel is a network call).
    if not parallel:
        return {name: _guarded(app, name, thunk) for name, thunk in jobs.items()}

    results: dict = {name: None for name in jobs}
    deadline = time.monotonic() + timeout
    # NOT used as a context manager: ``with ThreadPoolExecutor`` blocks on exit
    # until every worker finishes, which would let one hung section stall the
    # whole response and defeat the per-section timeout. Instead we collect what
    # is ready by the shared deadline and shut down WITHOUT waiting — a slow
    # upstream's thread lingers harmlessly (its own request timeout ends it) but
    # never blocks the brief.
    pool = ThreadPoolExecutor(max_workers=len(jobs))
    try:
        futures = {pool.submit(_guarded, app, name, thunk): name for name, thunk in jobs.items()}
        for future, name in futures.items():
            remaining = max(0.0, deadline - time.monotonic())
            try:
                results[name] = future.result(timeout=remaining)
            except FutureTimeout:
                log.warning("brief.section timed_out section=%s budget=%.1fs", name, timeout)
            except Exception as exc:  # noqa: BLE001 — defensive; _guarded already catches
                log.warning("brief.section failed section=%s err=%s", name, type(exc).__name__)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return results


def _guarded(app, name: str, thunk):
    """Run one section thunk in an app context, timing it and swallowing errors."""
    started = time.monotonic()
    try:
        if app is not None:
            with app.app_context():
                result = thunk()
        else:  # already inside a context (or none available) — run inline
            result = thunk()
        log.info("brief.section ok section=%s ms=%d", name, int((time.monotonic() - started) * 1000))
        return result
    except Exception as exc:  # noqa: BLE001 — a section must never fail the brief
        log.warning("brief.section error section=%s err=%s ms=%d",
                    name, type(exc).__name__, int((time.monotonic() - started) * 1000))
        return None


def _run_suggestion_engine(user, config: dict, brief_context: dict):
    """Epic E4 entry point, called from inside the same guarded-thunk
    machinery every other section uses -- imported lazily so a Daily Brief
    request never pays for importing the suggestion engine/rule modules
    unless a suggestion is actually being requested."""
    from app.automation.suggestion_engine import run_suggestion_engine

    return run_suggestion_engine(user, config, brief_context)


def get_full_brief(user, date=None, tz_name: str | None = None,
                   cache_ttl_seconds: int = 900, section_timeout: float = 6.0,
                   parallel: bool = True, suggestion_config: dict | None = None) -> dict:
    """Build the full Daily Brief envelope for ``user`` on ``date`` (default:
    today). ``date`` is an optional ``YYYY-MM-DD`` string — a malformed value
    raises ``ValueError`` so the API can answer 400. Never raises otherwise: any
    section failure degrades to empty/null and the envelope is always complete.

    ``suggestion_config`` (Epic E4) is the Flask config dict, passed explicitly
    (mirroring ``collect_service.collect``'s convention for LLM-consuming
    code) so the suggestion engine can reach Gemini settings; omitted/``None``
    skips the suggestion engine entirely and ``topSuggestion`` is ``null``.
    """
    tz = brief_service._tz(tz_name)
    target = brief_service.parse_brief_date(date, tz)  # ValueError on malformed input
    now_utc = datetime.now(timezone.utc)
    now_local = now_utc.astimezone(tz)
    is_today = target == now_local.date()
    date_key = target.isoformat()

    app = current_app._get_current_object() if has_app_context() else None
    log.info("brief.start user=%s date=%s today=%s parallel=%s",
             getattr(user, "id", "?"), date_key, is_today, parallel and app is not None)

    # Wave 1 — independent sections fan out concurrently. Weather is only
    # meaningful for the live day (a past/future brief stays weatherless), so it
    # only joins the wave when the brief is for today.
    wave1 = {
        "calendar_events": lambda: _today_events(user, target, tz),
        "tasks": lambda: tasks_section.build(user, tz, target),
        "email": lambda: email_section.build(user, target),
        "reminders": lambda: reminders_section.build(user, tz, target),
    }
    if is_today:
        wave1["weather"] = lambda: brief_service._current_weather(user, date_key, cache_ttl_seconds)

    can_parallel = parallel and app is not None
    r1 = _run_jobs(app, wave1, section_timeout, can_parallel)

    events = r1.get("calendar_events") or []
    tasks = r1.get("tasks") or []
    email_groups = r1.get("email") or []
    reminders = r1.get("reminders") or []
    weather = r1.get("weather") if is_today else None

    # Calendar enrichment is pure/CPU-only — do it inline (no thread needed).
    calendar = calendar_section.build(events)

    # Wave 2 — travel needs the resolved event list, so it runs after wave 1.
    travel = None
    if is_today:
        r2 = _run_jobs(
            app,
            {"travel": lambda: brief_service._next_travel(
                user, events, now_utc, tz, date_key, cache_ttl_seconds)},
            section_timeout, can_parallel,
        )
        travel = r2.get("travel")
        # Epic E3: if live-location weather is missing, surface destination weather
        # from the travel plan so /api/brief is not weather=null after enrichment.
        if weather is None and travel:
            weather = brief_service._weather_from_travel(travel)

    greeting = build_brief_greeting(getattr(user, "display_name", None), calendar, now=now_local)
    summary = summary_section.build_summary(
        calendar=calendar, tasks=tasks, reminders=reminders, email_groups=email_groups,
        weather=weather, travel=travel, tz=tz,
    )
    suggestions = summary_section.build_suggestions(
        calendar=calendar, tasks=tasks, reminders=reminders, email_groups=email_groups,
        weather=weather, travel=travel, now_local=now_local,
    )

    brief = {
        "date": date_key,
        "greeting": greeting,
        "weather": weather,
        "travel": travel,
        "calendar": calendar,
        "tasks": tasks,
        "reminders": reminders,
        "importantEmails": email_groups,
        "summary": summary,
        "suggestions": suggestions,
    }

    # Epic E4 — additive only: every key above is E3's original envelope,
    # unchanged. Guarded exactly like every other section (per-section
    # timeout, exceptions swallowed to None) so a rule/AI failure or slow
    # Gemini call degrades to `topSuggestion: null`, never blocks or fails
    # the brief. Skipped entirely (stays null) when the caller doesn't pass
    # `suggestion_config` — e.g. `US-E4-API-1`'s own `/generate` endpoint
    # builds this same envelope via `get_full_brief` for its `brief_context`,
    # without wanting a nested suggestion-engine run in the process.
    top_suggestion = None
    if suggestion_config is not None:
        r3 = _run_jobs(
            app, {"top_suggestion": lambda: _run_suggestion_engine(user, suggestion_config, brief)},
            section_timeout, can_parallel,
        )
        winner = r3.get("top_suggestion")
        top_suggestion = winner.to_public_dict() if winner else None
    brief["topSuggestion"] = top_suggestion

    log.info(
        "brief.done user=%s date=%s events=%d tasks=%d reminders=%d email_groups=%d "
        "weather=%s travel=%s suggestions=%d top_suggestion=%s",
        getattr(user, "id", "?"), date_key, len(calendar), len(tasks), len(reminders),
        len(email_groups), weather is not None, travel is not None, len(suggestions),
        top_suggestion is not None,
    )
    return brief
