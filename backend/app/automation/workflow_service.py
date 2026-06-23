"""CRUD + run recording for saved automation workflows, with ownership checks.

Workflows are generic: a name, a natural-language goal, a trigger, and an action
config (which tool(s) to run). No business-domain assumptions.
"""
from __future__ import annotations

import uuid

from app.extensions import db
from app.integrations.core.permission_policy import OwnershipError
from app.models import (
    RUN_RUNNING,
    AutomationRun,
    AutomationWorkflow,
)
from app.models.types import utcnow


def _as_uuid(value):
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        raise OwnershipError("Resource not found.")


def create_workflow(user, *, name, natural_language_goal=None, trigger_type="manual",
                    trigger_config=None, action_config=None, enabled=False) -> AutomationWorkflow:
    workflow = AutomationWorkflow(
        user_id=user.id,
        name=name,
        natural_language_goal=natural_language_goal,
        trigger_type=trigger_type,
        trigger_config=trigger_config or {},
        action_config=action_config or {},
        enabled=bool(enabled),
    )
    db.session.add(workflow)
    db.session.commit()
    return workflow


def list_workflows(user) -> list[AutomationWorkflow]:
    return (
        AutomationWorkflow.query.filter_by(user_id=user.id)
        .order_by(AutomationWorkflow.created_at.desc())
        .all()
    )


def get_workflow(user, workflow_id) -> AutomationWorkflow:
    workflow = db.session.get(AutomationWorkflow, _as_uuid(workflow_id))
    if workflow is None or str(workflow.user_id) != str(user.id):
        raise OwnershipError("Workflow not found.")
    return workflow


def update_workflow(user, workflow_id, **fields) -> AutomationWorkflow:
    workflow = get_workflow(user, workflow_id)
    for key in ("name", "natural_language_goal", "trigger_type", "trigger_config", "action_config", "enabled"):
        if key in fields and fields[key] is not None:
            setattr(workflow, key, fields[key])
    db.session.commit()
    return workflow


def delete_workflow(user, workflow_id) -> None:
    workflow = get_workflow(user, workflow_id)
    db.session.delete(workflow)
    db.session.commit()


def start_run(workflow, input_summary=None) -> AutomationRun:
    run = AutomationRun(workflow_id=workflow.id, status=RUN_RUNNING, input_summary=input_summary)
    db.session.add(run)
    db.session.commit()
    return run


def finish_run(run, *, status, output_summary=None, error_message=None) -> AutomationRun:
    run.status = status
    run.output_summary = output_summary
    run.error_message = error_message
    run.completed_at = utcnow()
    db.session.commit()
    return run


def list_runs(user, workflow_id) -> list[AutomationRun]:
    workflow = get_workflow(user, workflow_id)  # ownership enforced
    return (
        AutomationRun.query.filter_by(workflow_id=workflow.id)
        .order_by(AutomationRun.started_at.desc())
        .all()
    )
