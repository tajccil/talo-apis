"""Advances an ``OrchestrationRun`` one ready batch of tasks at a time.

Called repeatedly (via ``POST /api/automation/orchestrate/<id>/continue``) by
a polling frontend rather than driven by one long-lived request — see the
package docstring for why. Each call is a complete, self-contained step: find
every task whose dependencies are satisfied, run the non-sensitive ones now
(independent ones concurrently — they're outbound HTTP calls, so a small
thread pool is a plain win despite the GIL), pause the sensitive ones for
confirmation, and persist the result before returning.
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor

from flask import current_app

from app.automation import collect_service, execution_policy, intent_schemas
from app.automation.orchestrator import dependency_rules
from app.integrations.core.permission_policy import IntegrationError, UpstreamServiceError
from app.models.orchestration_run import (
    RUN_AWAITING_CONFIRMATION,
    RUN_DONE,
    RUN_PLANNING,
    RUN_RUNNING,
    TASK_AWAITING_CONFIRMATION,
    TASK_DONE,
    TASK_FAILED,
    TASK_PENDING,
    TASK_RUNNING,
    TASK_SKIPPED,
    OrchestrationRun,
)
from app.models.types import utcnow

log = logging.getLogger(__name__)

_MAX_WORKERS = 4
_TERMINAL = (TASK_DONE, TASK_FAILED, TASK_SKIPPED)


def create_run(user, message: str, conversation_id: str | None, tasks: list[dict]) -> OrchestrationRun:
    run = OrchestrationRun(
        user_id=str(user.id), conversation_id=conversation_id, message=message,
        tasks=tasks, status=RUN_PLANNING,
    )
    run.save()
    return run


def get_owned_run(user, run_id: str) -> OrchestrationRun | None:
    try:
        return OrchestrationRun.objects(id=run_id, user_id=str(user.id)).first()
    except Exception:  # noqa: BLE001 — a malformed id is "not found", not a 500
        return None


def _by_id(tasks: list[dict]) -> dict[str, dict]:
    return {t["id"]: t for t in tasks}


def _ready_and_skip(tasks: list[dict]) -> list[dict]:
    """Tasks whose deps are all DONE. Side effect: any task blocked by a
    failed/skipped/declined dependency is marked SKIPPED right here, so
    failures propagate downstream without executing anything that depends on
    a step that never happened.
    """
    by_id = _by_id(tasks)
    ready = []
    for t in tasks:
        if t["status"] != TASK_PENDING:
            continue
        dep_statuses = [by_id.get(d, {}).get("status") for d in (t.get("depends_on") or [])]
        if any(s in (TASK_FAILED, TASK_SKIPPED) for s in dep_statuses):
            t["status"] = TASK_SKIPPED
            t["error"] = "Skipped — a task it depends on failed or was declined."
            continue
        if all(s == TASK_DONE for s in dep_statuses):
            ready.append(t)
    return ready


def _run_one(app, user, config, task: dict, tasks_by_id: dict[str, dict]) -> None:
    # Connector code several layers down (token_manager, base_connector) reads
    # Flask's ``current_app`` directly rather than a passed-in config, so each
    # worker thread needs its own application context pushed — it has none by
    # default, unlike the request thread ``advance()`` runs on.
    with app.app_context():
        _run_one_in_context(user, config, task, tasks_by_id)


def _run_one_in_context(user, config, task: dict, tasks_by_id: dict[str, dict]) -> None:
    schema = intent_schemas.for_tool(task.get("tool"))
    if schema is None:
        task["status"] = TASK_FAILED
        task["error"] = f"Unknown tool '{task.get('tool')}'."
        return

    dependency_rules.augment_with_upstream_context(task, tasks_by_id)

    collected = task.get("collected") or {}
    if not schema.is_complete(collected):
        missing = [q["question"] for q in schema.questions_for(collected)]
        task["status"] = TASK_FAILED
        task["error"] = ("Missing: " + "; ".join(missing)) if missing else "Missing required details."
        return

    now = collect_service.current_time(config)
    payload = schema.compile(collected, now, config.get("DEFAULT_TIMEZONE"))

    payload, resolve_error = collect_service.resolve_by_title(user, schema.tool, collected, payload, now)
    if resolve_error:
        task["status"] = TASK_FAILED
        task["error"] = resolve_error
        return

    task["payload"] = payload
    task["status"] = TASK_RUNNING

    attempts = 0
    while True:
        attempts += 1
        try:
            outcome = execution_policy.run(user, schema.tool, payload, confirmed=True)
            task["status"] = TASK_DONE
            task["result"] = outcome.get("result")
            return
        except UpstreamServiceError as exc:
            # Mirrors the one-retry-on-transient-upstream-error pattern already
            # used for the 401 token-cache race (base_connector.py) — a second
            # failure is reported, not retried again.
            if attempts < 2:
                continue
            task["status"] = TASK_FAILED
            task["error"] = getattr(exc, "message", str(exc))
            return
        except IntegrationError as exc:
            task["status"] = TASK_FAILED
            task["error"] = getattr(exc, "message", str(exc))
            return
        except Exception as exc:  # noqa: BLE001 — one task's bug must never sink the run
            log.exception("orchestrator: task %s failed", task.get("id"))
            task["status"] = TASK_FAILED
            task["error"] = str(exc)
            return


def _overall_status(tasks: list[dict]) -> str:
    if any(t["status"] == TASK_AWAITING_CONFIRMATION for t in tasks):
        return RUN_AWAITING_CONFIRMATION
    if all(t["status"] in _TERMINAL for t in tasks):
        return RUN_DONE
    return RUN_RUNNING


def advance(user, config, run: OrchestrationRun) -> OrchestrationRun:
    tasks = run.tasks
    by_id = _by_id(tasks)
    ready = _ready_and_skip(tasks)

    to_execute, awaiting = [], []
    for t in ready:
        if t.get("sensitive") and not t.get("confirmed"):
            t["status"] = TASK_AWAITING_CONFIRMATION
            awaiting.append(t)
        else:
            to_execute.append(t)

    if to_execute:
        app = current_app._get_current_object()
        with ThreadPoolExecutor(max_workers=min(_MAX_WORKERS, len(to_execute))) as pool:
            futures = [pool.submit(_run_one, app, user, config, t, by_id) for t in to_execute]
            for fut in futures:
                fut.result()  # exceptions are caught inside _run_one; this just re-raises real bugs

    # Safety valve: structurally the dependency graph is acyclic (see
    # dependency_rules.py), so this should never fire — but if it somehow
    # does, fail the remainder instead of polling forever.
    if not to_execute and not awaiting and not all(t["status"] in _TERMINAL for t in tasks):
        for t in tasks:
            if t["status"] == TASK_PENDING:
                t["status"] = TASK_FAILED
                t["error"] = "Blocked: a dependency never became ready."

    run.tasks = list(tasks)
    run.status = _overall_status(tasks)
    run.updated_at = utcnow()
    run.save()
    return run


def confirm(user, config, run: OrchestrationRun, task_id: str, approved: bool) -> OrchestrationRun:
    task = _by_id(run.tasks).get(task_id)
    if task is None:
        raise IntegrationError(f"Unknown task '{task_id}' in this run.")
    if task["status"] != TASK_AWAITING_CONFIRMATION:
        raise IntegrationError(f"Task '{task_id}' is not awaiting confirmation.")

    if approved:
        task["confirmed"] = True
        task["status"] = TASK_PENDING  # picked up again on the advance() below
    else:
        task["status"] = TASK_SKIPPED
        task["error"] = "Declined by user."

    run.tasks = list(run.tasks)
    run.save()
    return advance(user, config, run)
