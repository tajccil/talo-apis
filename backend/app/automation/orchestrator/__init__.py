"""Multi-task automation orchestrator.

Turns one chat message that names several distinct actions ("schedule a
meeting, create a Teams link, and email the agenda") into an ordered set of
tool calls, executed automatically with dependencies resolved between them.

This is a strict superset of the existing single-intent flow
(``app.automation.collect_service.collect``), not a replacement: the
:mod:`intent_analyzer` only takes over when it detects 2+ distinct actions in
one message; a single action still goes through the existing conversational
``collect()`` flow unchanged, so today's UX and tests are unaffected.

Progress is delivered via fast polling, not a long-lived streamed connection —
the deployment runs a handful of sync gunicorn workers (see
``backend/entrypoint.sh``), and pinning one for the entire duration of a
multi-step run would risk starving the app under just a couple of concurrent
runs. Each ``advance()`` call executes one ready batch of tasks and returns;
the client re-calls it every few hundred milliseconds until the run is done.
"""
