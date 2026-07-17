"""Job management API: poll status, cancel, and stream progress for the async
LLM jobs created via ``POST /api/automation/collect/async`` (and, internally, the
streaming chat path). Every job is scoped to ``g.current_user`` — a caller can
only see or cancel their own jobs.

This is an ADDITIVE surface; the existing synchronous automation routes keep
their exact contracts. Clients that want fire-and-poll use these endpoints.
"""
from __future__ import annotations

import json

from flask import Blueprint, Response, current_app, g, jsonify, stream_with_context
from mongoengine.errors import ValidationError

from app.auth.session import login_required
from app.models import JOB_COMPLETED, JOB_FAILED, AsyncJob
from app.tasks import events

jobs_bp = Blueprint("jobs", __name__, url_prefix="/api/jobs")


def _owned_job(job_id: str) -> AsyncJob | None:
    try:
        return AsyncJob.objects(id=job_id, user_id=str(g.current_user.id)).first()
    except ValidationError:  # malformed ObjectId -> not found
        return None


def _sse(event: str, data) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _terminal_event(status: str) -> str:
    if status == JOB_COMPLETED:
        return events.EVENT_DONE
    if status == JOB_FAILED:
        return events.EVENT_ERROR
    return events.EVENT_CANCELLED


@jobs_bp.get("/<job_id>")
@login_required
def get_job(job_id):
    """Current status/progress/result/error for one job (owner only)."""
    job = _owned_job(job_id)
    if job is None:
        return jsonify({"error": "not_found", "message": "Job not found."}), 404
    return jsonify(job.to_public_dict())


@jobs_bp.delete("/<job_id>")
@login_required
def cancel_job(job_id):
    """Request cancellation. The worker stops cooperatively between steps; a job
    that has already finished is returned unchanged."""
    job = _owned_job(job_id)
    if job is None:
        return jsonify({"error": "not_found", "message": "Job not found."}), 404
    if not job.is_terminal:
        job.cancel_requested = True
        job.add_log("cancel requested")
        job.save()
    return jsonify({"cancelled": True, "job_id": job_id, "status": job.status})


@jobs_bp.get("/<job_id>/stream")
@login_required
def stream_job(job_id):
    """SSE relay of a job's progress. Reads the authoritative status from the DB
    first (so a client connecting after completion still gets the result), then
    tails Redis pub/sub for the live portion. Falls back to the stored terminal
    state if streaming is unavailable (Redis down)."""
    job = _owned_job(job_id)
    if job is None:
        return jsonify({"error": "not_found", "message": "Job not found."}), 404

    heartbeat = int(current_app.config.get("SSE_HEARTBEAT_SECONDS", 15))

    def gen():
        yield _sse("status", job.to_public_dict())
        if job.is_terminal:
            yield _sse(_terminal_event(job.status), job.to_public_dict())
            yield _sse(events.EVENT_FINISHED, {"status": job.status})
            return
        for event, data in events.subscribe(job_id, heartbeat_seconds=heartbeat):
            if event == "heartbeat":
                yield ": keep-alive\n\n"
                # Covers the race where the worker finished just before/around our
                # subscribe (pub/sub is fire-and-forget): trust the DB.
                fresh = _owned_job(job_id)
                if fresh is not None and fresh.is_terminal:
                    yield _sse(_terminal_event(fresh.status), fresh.to_public_dict())
                    yield _sse(events.EVENT_FINISHED, {"status": fresh.status})
                    return
                continue
            yield _sse(event, data)
            if event == events.EVENT_FINISHED:
                return
        # subscribe() yielded nothing => Redis unavailable. The job was run inline,
        # so its terminal state is already in the DB.
        fresh = _owned_job(job_id)
        if fresh is not None:
            yield _sse(_terminal_event(fresh.status) if fresh.is_terminal else "status",
                       fresh.to_public_dict())
            yield _sse(events.EVENT_FINISHED, {"status": fresh.status})

    return Response(
        stream_with_context(gen()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
