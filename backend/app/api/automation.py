"""Automation API: tool catalog, intent interpretation, execute/approve flow,
and workflow CRUD. Gated by the GOOGLE_AUTOMATION_ENABLED feature flag.

Write tools always go preview -> approve. /execute returns a preview for write
tools; /approve performs the write only with explicit confirmation.
"""
from __future__ import annotations

import json

from flask import Blueprint, Response, abort, current_app, g, jsonify, request, stream_with_context

from app.auth.session import login_required
from app.automation import (
    action_summary,
    clarifier,
    calendar_flow,
    collect_service,
    conversation_context,
    execution_policy,
    intent_router,
    intent_schemas,
    llm_extractor,
    tool_registry,
    workflow_service,
)
from app.automation.orchestrator import dependency_rules, intent_analyzer, task_planner
from app.automation.orchestrator import engine as orch_engine
from app.extensions import limiter
from app.integrations.core import permission_policy as pp
from app.models import RUN_AWAITING_APPROVAL, RUN_FAILED, RUN_SUCCEEDED

automation_bp = Blueprint("automation", __name__, url_prefix="/api/automation")


def _automation_limit():
    return current_app.config["AUTOMATION_RATE_LIMIT"]


@automation_bp.before_request
def _check_enabled():
    if not current_app.config.get("GOOGLE_AUTOMATION_ENABLED", True):
        abort(503, description="Automation is disabled (GOOGLE_AUTOMATION_ENABLED=false).")


@automation_bp.get("/tools")
@login_required
def list_tools():
    tools = [{
        "name": spec.name,
        "connector": spec.connector_key,
        "action": spec.action,
        "mode": spec.mode,
        "requires_confirmation": spec.requires_confirmation,
        "description": spec.description,
        "input_schema": spec.input_schema,
    } for spec in tool_registry.catalog()]
    return jsonify({"tools": tools})


def _apply_llm_suggestion(routed: dict, llm: dict) -> dict:
    """Promote the LLM's tool + filled params to the top suggestion (deduped)."""
    tool = llm["tool"]
    top = {
        "tool": tool,
        "params": llm.get("params") or {},
        "matched_keywords": [],
        "source": "ai",
        "reason": llm.get("reason", ""),
    }
    others = [s for s in routed.get("suggestions", []) if s.get("tool") != tool]
    routed["suggestions"] = [top] + others
    routed["matched"] = True
    return routed


@automation_bp.post("/interpret")
@login_required
@limiter.limit(_automation_limit)
def interpret():
    data = request.get_json(silent=True) or {}
    instruction = data.get("instruction", "")
    routed = intent_router.route(instruction)

    # When a Gemini key is configured, let the model choose the tool and fill its
    # parameters from the catalog's schemas. Falls back silently to the rule-based
    # result on any error (no key, bad model, network, malformed output).
    llm = None
    if llm_extractor.is_enabled(current_app.config):
        llm = llm_extractor.route(current_app.config, instruction, tool_registry.catalog())
        if llm and llm.get("tool") and tool_registry.get_spec(llm["tool"]):
            routed = _apply_llm_suggestion(routed, llm)

    llm_tool = (llm or {}).get("tool")
    llm_field_suggestions = (llm or {}).get("suggestions") or {}

    # Annotate each suggestion with connectivity + confirmation requirements.
    for suggestion in routed["suggestions"]:
        spec = tool_registry.get_spec(suggestion["tool"])
        if spec:
            suggestion["mode"] = spec.mode
            suggestion["requires_confirmation"] = spec.requires_confirmation
            suggestion["connected"] = pp.has_service(g.current_user, spec.connector_key)
            suggestion["clarification"] = clarifier.describe(
                suggestion["tool"],
                suggestion.get("params") or {},
                instruction,
                llm_field_suggestions if suggestion["tool"] == llm_tool else None,
            )
    return jsonify(routed)


@automation_bp.post("/collect")
@login_required
@limiter.limit(_automation_limit)
def collect():
    """Drive the requirement-collection flow for one user message.

    Body: ``{"message": str, "state": <prior state | null>}``. Returns the
    detected intent, the merged ``collected`` fields, the questions for any
    still-missing required fields, and — once complete — the compiled tool
    payload to approve. Nothing is executed here; approval goes through
    ``/execute`` (read) or ``/approve`` (write).
    """
    data = request.get_json(silent=True) or {}
    message = data.get("message", "")
    state = data.get("state")
    conversation_id = data.get("conversation_id")
    # Ids of files the composer attached to this message, so a content question
    # ("what is it saying") is answered about the file, not routed to a tool.
    attachment_ids = data.get("attachment_ids")
    if not isinstance(attachment_ids, list):
        attachment_ids = None
    # Ephemeral: the browser sends the device position (with the user's
    # permission) only to resolve a "here"-style query. It is never stored.
    user_location = data.get("user_location")
    # The browser's IANA zone (Intl.DateTimeFormat().resolvedOptions().timeZone),
    # so "today"/"10pm"/past-time checks are judged against the user's actual
    # clock rather than the server's DEFAULT_TIMEZONE. Never stored; validated
    # server-side (see collect_service._valid_tz_name) before use.
    timezone = data.get("timezone")
    if not str(message).strip():
        return jsonify({"error": "bad_request", "message": "'message' is required."}), 400
    return jsonify(collect_service.collect(
        g.current_user, current_app.config, message, state,
        conversation_id=conversation_id, user_location=user_location,
        attachment_ids=attachment_ids, timezone=timezone,
    ))


@automation_bp.post("/chat/stream")
@login_required
@limiter.limit(_automation_limit)
def chat_stream():
    """Streaming counterpart to ``/collect``: same request body, but the
    assistant's free-form prose reply (a vision answer or smalltalk) streams
    incrementally as Server-Sent Events, and both the user's and the
    assistant's message are persisted server-side once the turn resolves.

    Structured/tool-routing results (slot-filling questions, a completed
    payload awaiting approval) are unchanged from ``/collect`` — delivered as
    one ``done`` event with the identical JSON shape, not streamed token by
    token, since the frontend's chip/approve UI needs it atomically.
    """
    data = request.get_json(silent=True) or {}
    message = data.get("message", "")
    state = data.get("state")
    conversation_id = data.get("conversation_id")
    attachment_ids = data.get("attachment_ids")
    if not isinstance(attachment_ids, list):
        attachment_ids = None
    user_location = data.get("user_location")
    timezone = data.get("timezone")
    if not str(message).strip():
        return jsonify({"error": "bad_request", "message": "'message' is required."}), 400

    user = g.current_user
    config = current_app.config

    def gen():
        for event_name, payload in collect_service.stream_reply(
            user, config, message, state, conversation_id=conversation_id,
            user_location=user_location, attachment_ids=attachment_ids, timezone=timezone,
        ):
            yield f"event: {event_name}\ndata: {json.dumps(payload)}\n\n"

    return Response(
        stream_with_context(gen()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@automation_bp.post("/orchestrate")
@login_required
@limiter.limit(_automation_limit)
def orchestrate():
    """Multi-task entry point: splits one message into N ordered tasks (see
    ``app.automation.orchestrator``) and runs the first ready batch immediately.

    Body: ``{"message": str, "conversation_id": str|null}``. If the message
    only names one action, returns ``{"single_task": true}`` so the client
    falls back to the existing ``/collect`` flow unchanged. Otherwise returns
    the created run — poll ``/orchestrate/<run_id>/continue`` until its
    ``status`` is ``"done"``.
    """
    data = request.get_json(silent=True) or {}
    message = data.get("message", "")
    conversation_id = data.get("conversation_id")
    if not str(message).strip():
        return jsonify({"error": "bad_request", "message": "'message' is required."}), 400

    user = g.current_user
    config = current_app.config
    history_messages = conversation_context.load_recent_messages(user, conversation_id)
    history_text = conversation_context.build_history_text(history_messages)

    items = intent_analyzer.analyze(config, message, history=history_text)
    if len(items) <= 1:
        return jsonify({"single_task": True})

    tasks = task_planner.build_tasks(user, config, items, history=history_text)
    dependency_rules.infer_dependencies(tasks)
    run = orch_engine.create_run(user, message, conversation_id, tasks)
    run = orch_engine.advance(user, config, run)
    return jsonify(run.to_public_dict()), 201


@automation_bp.post("/orchestrate/<run_id>/continue")
@login_required
@limiter.limit(_automation_limit)
def orchestrate_continue(run_id):
    """Advance a run by one ready batch of tasks. The client polls this
    every few hundred ms until ``status`` is ``"done"`` (see the orchestrator
    package docstring for why this is polling, not a streamed connection).
    """
    run = orch_engine.get_owned_run(g.current_user, run_id)
    if run is None:
        return jsonify({"error": "not_found", "message": "Run not found."}), 404
    run = orch_engine.advance(g.current_user, current_app.config, run)
    return jsonify(run.to_public_dict())


@automation_bp.post("/orchestrate/<run_id>/confirm")
@login_required
@limiter.limit(_automation_limit)
def orchestrate_confirm(run_id):
    """Approve or decline one sensitive task (delete/cancel/etc.) that's
    paused a run. Body: ``{"task_id": str, "approve": bool}``.
    """
    run = orch_engine.get_owned_run(g.current_user, run_id)
    if run is None:
        return jsonify({"error": "not_found", "message": "Run not found."}), 404
    data = request.get_json(silent=True) or {}
    task_id = data.get("task_id")
    if not task_id:
        return jsonify({"error": "bad_request", "message": "'task_id' is required."}), 400
    try:
        run = orch_engine.confirm(g.current_user, current_app.config, run, task_id, bool(data.get("approve")))
    except pp.IntegrationError as exc:
        return jsonify({"error": "bad_request", "message": exc.message}), 400
    return jsonify(run.to_public_dict())


@automation_bp.post("/orchestrate/<run_id>/provide")
@login_required
@limiter.limit(_automation_limit)
def orchestrate_provide(run_id):
    """Supply the missing detail for a task that paused the run (status
    ``awaiting_input`` — e.g. a Meet with no invitee). Body:
    ``{"task_id": str, "answer": str}``. The task keeps everything it already
    knew (date, time, title); only the gap is filled from ``answer``. If the
    answer still leaves a required field open the task stays ``awaiting_input``
    and asks for the remainder; otherwise the run resumes.
    """
    run = orch_engine.get_owned_run(g.current_user, run_id)
    if run is None:
        return jsonify({"error": "not_found", "message": "Run not found."}), 404
    data = request.get_json(silent=True) or {}
    task_id = data.get("task_id")
    if not task_id:
        return jsonify({"error": "bad_request", "message": "'task_id' is required."}), 400
    if not str(data.get("answer", "")).strip():
        return jsonify({"error": "bad_request", "message": "'answer' is required."}), 400
    try:
        run = orch_engine.provide_input(
            g.current_user, current_app.config, run, task_id, str(data.get("answer"))
        )
    except pp.IntegrationError as exc:
        return jsonify({"error": "bad_request", "message": exc.message}), 400
    return jsonify(run.to_public_dict())


@automation_bp.post("/execute")
@login_required
@limiter.limit(_automation_limit)
def execute():
    """Read tools run now; write tools return a preview requiring approval."""
    data = request.get_json(silent=True) or {}
    tool = data.get("tool")
    params = data.get("params") or {}
    confirmed = bool(data.get("confirmed", False))
    prior_state = data.get("state")
    if not tool:
        return jsonify({"error": "bad_request", "message": "'tool' is required."}), 400
    outcome = execution_policy.run(g.current_user, tool, params, confirmed=confirmed)
    chat_state = calendar_flow.enrich_execute_response(
        tool, params, outcome.get("result"), prior_state,
    )
    if chat_state:
        outcome["chat_state"] = chat_state
    return jsonify(outcome)


def _intent_for(tool: str, requested: str | None) -> str | None:
    """The caller's intent, or the tool's default one (tools can back several)."""
    if requested and intent_schemas.for_intent(requested):
        return requested
    schema = intent_schemas.for_tool(tool)
    return schema.intent if schema else None


@automation_bp.post("/approve")
@login_required
@limiter.limit(_automation_limit)
def approve():
    """Execute a previously-previewed write action after explicit user approval.

    Responds with a ``summary``: one plain-English sentence describing what was
    done, so no client has to render the payload back at the user. Also mirrors
    ``/execute``'s ``chat_state`` enrichment: a write is exactly the case that
    needs its pending intent cleared afterward (see
    ``calendar_flow.enrich_execute_response`` — "no pending intent, the next
    message starts fresh"), so this must compute it too, not just reads.
    """
    data = request.get_json(silent=True) or {}
    tool = data.get("tool")
    params = data.get("params") or {}
    prior_state = data.get("state")
    if not tool:
        return jsonify({"error": "bad_request", "message": "'tool' is required."}), 400
    outcome = execution_policy.run(g.current_user, tool, params, confirmed=True)
    summary = action_summary.describe(
        _intent_for(tool, data.get("intent")), params, outcome.get("result"),
    )
    if summary:
        outcome["summary"] = summary
    chat_state = calendar_flow.enrich_execute_response(
        tool, params, outcome.get("result"), prior_state,
    )
    if chat_state:
        outcome["chat_state"] = chat_state
    return jsonify(outcome)


# --- workflows ---
@automation_bp.get("/workflows")
@login_required
def list_workflows():
    return jsonify({"workflows": [w.to_public_dict() for w in workflow_service.list_workflows(g.current_user)]})


@automation_bp.post("/workflows")
@login_required
def create_workflow():
    data = request.get_json(silent=True) or {}
    if not data.get("name"):
        return jsonify({"error": "bad_request", "message": "'name' is required."}), 400
    wf = workflow_service.create_workflow(
        g.current_user,
        name=data["name"],
        natural_language_goal=data.get("natural_language_goal"),
        trigger_type=data.get("trigger_type", "manual"),
        trigger_config=data.get("trigger_config"),
        action_config=data.get("action_config"),
        enabled=data.get("enabled", False),
    )
    return jsonify({"workflow": wf.to_public_dict()}), 201


@automation_bp.get("/workflows/<workflow_id>")
@login_required
def get_workflow(workflow_id):
    return jsonify({"workflow": workflow_service.get_workflow(g.current_user, workflow_id).to_public_dict()})


@automation_bp.patch("/workflows/<workflow_id>")
@login_required
def update_workflow(workflow_id):
    data = request.get_json(silent=True) or {}
    wf = workflow_service.update_workflow(g.current_user, workflow_id, **data)
    return jsonify({"workflow": wf.to_public_dict()})


@automation_bp.delete("/workflows/<workflow_id>")
@login_required
def delete_workflow(workflow_id):
    workflow_service.delete_workflow(g.current_user, workflow_id)
    return jsonify({"ok": True})


@automation_bp.get("/workflows/<workflow_id>/runs")
@login_required
def list_runs(workflow_id):
    runs = workflow_service.list_runs(g.current_user, workflow_id)
    return jsonify({"runs": [r.to_public_dict() for r in runs]})


@automation_bp.post("/workflows/<workflow_id>/run")
@login_required
@limiter.limit(_automation_limit)
def run_workflow(workflow_id):
    """Run a workflow's action. Write tools require auto_confirm in action_config;
    otherwise the run pauses awaiting approval and returns a preview.
    """
    workflow = workflow_service.get_workflow(g.current_user, workflow_id)
    action = workflow.action_config or {}
    tool = action.get("tool")
    params = action.get("params") or {}
    auto_confirm = bool(action.get("auto_confirm", False))

    if not tool:
        return jsonify({"error": "bad_request", "message": "Workflow has no action tool configured."}), 400

    run = workflow_service.start_run(workflow, input_summary=workflow.natural_language_goal)
    try:
        outcome = execution_policy.run(g.current_user, tool, params, confirmed=auto_confirm)
        if outcome.get("mode") == "write" and not outcome.get("executed"):
            workflow_service.finish_run(run, status=RUN_AWAITING_APPROVAL,
                                        output_summary="Awaiting user approval for a write action.")
        else:
            workflow_service.finish_run(run, status=RUN_SUCCEEDED, output_summary="Completed.")
        return jsonify({"run": run.to_public_dict(), "outcome": outcome})
    except pp.IntegrationError as exc:
        workflow_service.finish_run(run, status=RUN_FAILED, error_message=exc.message)
        raise
    except Exception as exc:  # noqa: BLE001
        workflow_service.finish_run(run, status=RUN_FAILED, error_message=str(exc))
        raise
