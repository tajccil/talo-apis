"""Model package. Importing this registers every model on the shared db
metadata so Flask-Migrate/Alembic can autogenerate and create tables.
"""
from __future__ import annotations

from app.models.audit_log import AuditLog
from app.models.automation_run import (
    RUN_AWAITING_APPROVAL,
    RUN_FAILED,
    RUN_PENDING,
    RUN_REJECTED,
    RUN_RUNNING,
    RUN_SUCCEEDED,
    AutomationRun,
)
from app.models.automation_workflow import (
    TRIGGER_EVENT,
    TRIGGER_MANUAL,
    TRIGGER_SCHEDULE,
    AutomationWorkflow,
)
from app.models.connected_account import (
    CONNECTION_ACTIVE,
    CONNECTION_EXPIRED,
    CONNECTION_REVOKED,
    ConnectedAccount,
)
from app.models.user import User

__all__ = [
    "User",
    "ConnectedAccount",
    "AutomationWorkflow",
    "AutomationRun",
    "AuditLog",
    "CONNECTION_ACTIVE",
    "CONNECTION_EXPIRED",
    "CONNECTION_REVOKED",
    "TRIGGER_MANUAL",
    "TRIGGER_SCHEDULE",
    "TRIGGER_EVENT",
    "RUN_PENDING",
    "RUN_RUNNING",
    "RUN_AWAITING_APPROVAL",
    "RUN_SUCCEEDED",
    "RUN_FAILED",
    "RUN_REJECTED",
]
