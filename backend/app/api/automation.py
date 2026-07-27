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
    email_flow,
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


def _celery_workers_reachable() -> bool:
    """True when at least one Celery worker answers ping (short timeout)."""
    try:
        from app.tasks.celery_app import celery

        replies = celery.control.inspect(timeout=0.5).ping()
        return bool(replies)
    except Exception:  # noqa: BLE001 - broker/inspect failures => treat as no workers
        return False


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
        client_ip=request.remote_addr,
    ))


@automation_bp.post("/collect/async")
@login_required
@limiter.limit(_automation_limit)
def collect_async():
    """Non-blocking variant of ``/collect``: enqueue the (blocking, LLM-bound)
    turn as an ``AsyncJob`` and return ``{job_id, status}`` immediately (202), so
    the HTTP worker isn't held for the LLM call. Poll ``GET /api/jobs/<id>`` or
    subscribe to ``GET /api/jobs/<id>/stream``; the finished job's ``result`` has
    the identical shape ``/collect`` returns. When the queue is disabled or Redis
    is down the job runs inline and comes back already ``completed``.

    Same request body as ``/collect``. The synchronous ``/collect`` is unchanged.
    """
    from app.models import JOB_KIND_COLLECT
    from app.tasks import queue as job_queue

    data = request.get_json(silent=True) or {}
    message = data.get("message", "")
    if not str(message).strip():
        return jsonify({"error": "bad_request", "message": "'message' is required."}), 400
    attachment_ids = data.get("attachment_ids")
    if not isinstance(attachment_ids, list):
        attachment_ids = None
    req = {
        "message": message,
        "state": data.get("state"),
        "conversation_id": data.get("conversation_id"),
        "user_location": data.get("user_location"),
        "attachment_ids": attachment_ids,
        "timezone": data.get("timezone"),
        # Captured here (request context) so the worker replay can derive an
        # approximate weather location when the browser sent no coordinates.
        "client_ip": request.remote_addr,
    }
    job = job_queue.enqueue_llm(
        JOB_KIND_COLLECT, g.current_user, req, conversation_id=data.get("conversation_id")
    )
    return jsonify(job.to_public_dict()), 202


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

    current_app.logger.info(
        "[Message] User message received conversation_id=%s message=%r",
        conversation_id, str(message)[:80],
    )

    user = g.current_user
    config = current_app.config
    # Capture the client IP in the request context now: the worker replay and the
    # in-process generator both run outside it, and it lets weather answer for an
    # approximate location when the browser sent no coordinates.
    client_ip = request.remote_addr
    sse_headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}

    # Preferred path: run the (blocking, LLM-bound) turn on a Celery WORKER and
    # relay its progress over Redis pub/sub, so the gunicorn worker only shuttles
    # bytes instead of executing Gemini. The worker publishes the SAME events this
    # endpoint emits in-process (meta/chunk/done/saved/error), so the frontend
    # contract is byte-identical. We SUBSCRIBE before dispatching so no early
    # event can be missed (pub/sub has no replay). Falls back to the in-process
    # generator below when the queue is disabled, Redis is unavailable, or no
    # Celery worker answers ping (local flask-only bring-up: Redis up, workers
    # down — otherwise ``.delay()`` succeeds and SSE heartbeats forever).
    from app.tasks import events as job_events

    use_queue = bool(config.get("QUEUE_ENABLED") and job_events.available())
    if use_queue and not _celery_workers_reachable():
        current_app.logger.warning(
            "chat/stream: QUEUE_ENABLED but no Celery workers reachable; "
            "falling back to in-process reply"
        )
        use_queue = False

    if use_queue:
        from app.models import JOB_KIND_CHAT, JOB_QUEUED, AsyncJob
        from app.tasks.llm_tasks import run_llm_job

        req = {
            "message": message, "state": state, "conversation_id": conversation_id,
            "user_location": user_location, "attachment_ids": attachment_ids,
            "timezone": timezone, "client_ip": client_ip,
        }
        job = AsyncJob(user_id=str(user.id), kind=JOB_KIND_CHAT,
                       conversation_id=conversation_id, request=req, status=JOB_QUEUED)
        job.add_log("queued")
        job.save()
        job_id = str(job.id)
        pubsub = job_events.open_subscription(job_id)  # subscribe BEFORE dispatch
        if pubsub is not None:
            try:
                run_llm_job.delay(job_id)
            except Exception:  # noqa: BLE001 - broker vanished -> fall back inline
                try:
                    pubsub.close()
                except Exception:  # noqa: BLE001
                    pass
                pubsub = None
        if pubsub is not None:
            heartbeat = int(config.get("SSE_HEARTBEAT_SECONDS", 15))

            def gen_queued():
                try:
                    for event, data in job_events.listen(pubsub, heartbeat):
                        if event == "heartbeat":
                            yield ": keep-alive\n\n"
                            continue
                        if event == job_events.EVENT_FINISHED:
                            return
                        yield f"event: {event}\ndata: {json.dumps(data)}\n\n"
                finally:
                    try:
                        pubsub.close()
                    except Exception:  # noqa: BLE001
                        pass

            return Response(stream_with_context(gen_queued()),
                            mimetype="text/event-stream", headers=sse_headers)
        # else: Redis went away between the availability check and subscribing —
        # fall through to the in-process path so the turn still completes.

    def gen():
        for event_name, payload in collect_service.stream_reply(
            user, config, message, state, conversation_id=conversation_id,
            user_location=user_location, attachment_ids=attachment_ids, timezone=timezone,
            client_ip=client_ip,
        ):
            yield f"event: {event_name}\ndata: {json.dumps(payload)}\n\n"

    return Response(stream_with_context(gen()), mimetype="text/event-stream", headers=sse_headers)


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

    # Reuse the provider already established in this conversation so multi-task
    # runs don't re-ask "Google or Microsoft?" (see collect_service memory).
    preferred = collect_service._recall_provider(conversation_id)
    tasks = task_planner.build_tasks(user, config, items, history=history_text, preferred=preferred)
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
    params = dict(data.get("params") or {})
    # An internal marker riding along on the compiled payload (see
    # collect_service.py, right after schema.compile()) -- never a real
    # connector param, popped off before dispatch.
    trim_mail_list = bool(params.pop("_mail_list_trim", False))
    confirmed = bool(data.get("confirmed", False))
    prior_state = data.get("state")
    if not tool:
        return jsonify({"error": "bad_request", "message": "'tool' is required."}), 400
    conversation_id = data.get("conversation_id")
    outcome = execution_policy.run(g.current_user, tool, params, confirmed=confirmed)
    # Persist the result set so a follow-up ("open the first one", "summarise it")
    # resolves from conversation memory — done for EVERY mail search here, since
    # the list view runs through /execute (only the deep-read path persists in
    # collect_service). Captured from the FULL result before any trim drops ids.
    if conversation_id and tool in ("gmail_search_messages", "outlook_mail_search_messages"):
        result = outcome.get("result")
        if isinstance(result, dict) and isinstance(result.get("messages"), list):
            collect_service._remember_email_context(
                conversation_id, email_flow.email_context_results(result["messages"]),
            )
    # Incomplete tasks from a list read — so "mark everything as done" can bind
    # to that set instead of re-listing the same inventory.
    if conversation_id and tool in ("tasks_list_tasks", "microsoft_todo_list_tasks"):
        result = outcome.get("result")
        if isinstance(result, dict) and isinstance(result.get("tasks"), list):
            prior = collect_service._recall_calendar_context(conversation_id) or {}
            service = "microsoft_todo" if "todo" in tool else "tasks"
            updated = collect_service.remember_incomplete_tasks(prior, result["tasks"], service)
            collect_service._remember_calendar_context(conversation_id, updated)
    if trim_mail_list and tool in ("gmail_search_messages", "outlook_mail_search_messages"):
        result = outcome.get("result")
        if isinstance(result, dict) and isinstance(result.get("messages"), list):
            result["messages"] = email_flow.trim_for_listing(result["messages"])
            result["display"] = "mail_list"
    chat_state = calendar_flow.enrich_execute_response(
        tool, params, outcome.get("result"), prior_state,
    )
    if conversation_id and tool in ("tasks_list_tasks", "microsoft_todo_list_tasks"):
        # Also surface last_incomplete_tasks on the client-carried chat_state.
        result = outcome.get("result")
        if isinstance(result, dict) and isinstance(result.get("tasks"), list):
            ctx = ((chat_state or {}).get("calendar_context")
                   or calendar_flow.calendar_context_from_state(prior_state) or {})
            service = "microsoft_todo" if "todo" in tool else "tasks"
            ctx = collect_service.remember_incomplete_tasks(ctx, result["tasks"], service)
            chat_state = {"calendar_context": ctx}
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
    outcome = collect_service.run_task_complete_writes(
        g.current_user, tool, params, confirmed=True,
    )
    summary = action_summary.describe(
        _intent_for(tool, data.get("intent")), params, outcome.get("result"),
    )
    if summary:
        outcome["summary"] = summary
    chat_state = calendar_flow.enrich_execute_response(
        tool, params, outcome.get("result"), prior_state,
    )
    if tool in ("tasks_complete_task", "microsoft_todo_complete_task") and (
        params.get("complete_all") or params.get("task_ids")
    ):
        ctx = ((chat_state or {}).get("calendar_context")
               or calendar_flow.calendar_context_from_state(prior_state) or {})
        ctx.pop("last_incomplete_tasks", None)
        chat_state = {"calendar_context": ctx}
    if chat_state:
        outcome["chat_state"] = chat_state
    # Epic E3 post-write travel enrichment (create/update, including rescheduled times).
    from app.automation import destination_travel
    if tool in destination_travel.CALENDAR_TRAVEL_ENRICH_TOOLS:
        try:
            enrich = destination_travel.enrich_after_calendar_write(
                g.current_user, tool=tool, payload=params, result=outcome.get("result"),
            )
        except Exception:  # noqa: BLE001
            enrich = None
        if enrich and enrich.get("status") in (
            "needs_place_selection", "needs_title_clarification",
        ):
            outcome["needs_place_selection"] = enrich.get("status") == "needs_place_selection"
            outcome["needs_title_clarification"] = (
                enrich.get("status") == "needs_title_clarification"
            )
            outcome["places"] = enrich.get("places")
            outcome["suggestions"] = enrich.get("suggestions") or []
            tip = enrich.get("message")
            if tip:
                outcome["summary"] = f"{outcome.get('summary') or ''}\n\n{tip}".strip()
            pending = enrich.get("pending")
            if pending and chat_state and isinstance(chat_state.get("calendar_context"), dict):
                chat_state["calendar_context"][destination_travel.PENDING_KEY] = pending
                outcome["chat_state"] = chat_state
            elif pending:
                outcome["chat_state"] = {
                    "calendar_context": {destination_travel.PENDING_KEY: pending},
                }
        elif enrich and enrich.get("travel"):
            outcome["travel"] = enrich["travel"]
            outcome["suggestions"] = enrich.get("suggestions") or []
            tip = enrich.get("summary")
            if tip:
                outcome["summary"] = f"{outcome.get('summary') or ''}\n\n{tip}".strip()
            if chat_state and isinstance(chat_state.get("calendar_context"), dict):
                chat_state["calendar_context"]["last_travel"] = enrich["travel"]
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
