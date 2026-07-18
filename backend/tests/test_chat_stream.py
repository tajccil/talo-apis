"""``POST /api/automation/chat/stream`` — the SSE counterpart to ``/collect``.

Structured/tool-routing results must be delivered as one ``done`` event with
exactly the JSON shape ``/collect`` already returns (no fake streaming); prose
replies (smalltalk here — no Gemini key configured in tests) stream via
``chunk`` events. Both the user's and the assistant's message must be
persisted server-side once the turn resolves, and a mid-generation failure
must surface as an ``error`` event rather than a crash.
"""
from __future__ import annotations

import json

from app.automation import collect_service
from app.models.chat_message import ChatMessage


def _create_convo(client, headers):
    r = client.post("/api/chat/conversations", json={}, headers=headers)
    assert r.status_code == 201, r.get_json()
    return r.get_json()["conversation_id"]


def _stream(client, headers, message, *, conversation_id=None, state=None):
    body = {"message": message, "state": state}
    if conversation_id:
        body["conversation_id"] = conversation_id
    r = client.post("/api/automation/chat/stream", json=body, headers=headers)
    assert r.status_code == 200
    assert r.mimetype == "text/event-stream"
    return _parse_sse(r.get_data(as_text=True))


def _parse_sse(raw: str) -> list[tuple[str, dict]]:
    events = []
    for frame in raw.split("\n\n"):
        frame = frame.strip()
        if not frame:
            continue
        event_name = None
        data_line = None
        for line in frame.split("\n"):
            if line.startswith("event:"):
                event_name = line[len("event:"):].strip()
            elif line.startswith("data:"):
                data_line = line[len("data:"):].strip()
        if event_name is not None and data_line is not None:
            events.append((event_name, json.loads(data_line)))
    return events


def test_structured_tool_result_emits_meta_and_done_no_chunks(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    cid = _create_convo(client, headers)
    events = _stream(
        client, headers,
        "Create a calendar event called client meeting tomorrow at 4 pm for 1 hour.",
        conversation_id=cid,
    )
    kinds = [name for name, _ in events]
    assert kinds == ["meta", "done", "saved"]
    assert events[0][1] == {"reply_mode": "structured"}

    done_payload = events[1][1]
    assert done_payload["matched"] is True
    assert done_payload["complete"] is True
    assert done_payload["collected"]["title"] == "Client meeting"
    assert "payload" in done_payload


def test_structured_complete_result_is_not_persisted_as_an_empty_bubble(client, app, make_user, auth_headers):
    """A matched, already-complete result (about to go through /execute or
    /approve) has neither `message` nor `ask` — there's nothing to say yet.
    Persisting it anyway would leave a blank "collecting" bubble in the
    conversation once the real /execute result is persisted separately."""
    headers = auth_headers(make_user())
    cid = _create_convo(client, headers)
    events = _stream(
        client, headers,
        "Create a calendar event called client meeting tomorrow at 4 pm for 1 hour.",
        conversation_id=cid,
    )
    saved_payload = next(p for name, p in events if name == "saved")
    assert saved_payload["assistant_message_id"] is None

    with app.app_context():
        msgs = list(ChatMessage.objects(conversation_id=cid).order_by("created_at"))
    assert msgs == []


def test_structured_done_matches_collect_endpoint_shape(client, make_user, auth_headers):
    """The `done` event's JSON must be exactly what /collect already returns
    for the identical input — no divergent shape for the streaming path."""
    headers = auth_headers(make_user())
    message = "Create a calendar event called client meeting tomorrow at 4 pm for 1 hour."

    collect_events = _stream(client, headers, message)
    done_payload = next(p for name, p in collect_events if name == "done")

    r = client.post("/api/automation/collect", json={"message": message, "state": None}, headers=headers)
    assert r.status_code == 200
    assert done_payload == r.get_json()


def test_smalltalk_reply_streams_chunks_then_done(client, make_user, auth_headers):
    headers = auth_headers(make_user())
    cid = _create_convo(client, headers)
    events = _stream(client, headers, "hi", conversation_id=cid)
    kinds = [name for name, _ in events]

    assert kinds[0] == "meta"
    assert events[0][1] == {"reply_mode": "stream"}
    assert kinds.count("chunk") >= 1
    assert kinds[-2:] == ["done", "saved"]

    done_payload = next(p for name, p in events if name == "done")
    assert done_payload["reply"] == "greeting"

    streamed_text = "".join(p["text"] for name, p in events if name == "chunk")
    assert streamed_text.strip() == done_payload["message"].strip()


def test_stream_persists_assistant_message_only(client, app, make_user, auth_headers):
    """The streaming endpoint persists the assistant's reply itself, but leaves
    the USER's message to the caller — the frontend already persists every
    user turn client-side (for both this flow and the separate task-orchestrator
    flow this endpoint knows nothing about), so persisting it here too would
    create a duplicate row for the same turn."""
    headers = auth_headers(make_user())
    cid = _create_convo(client, headers)
    events = _stream(client, headers, "hi", conversation_id=cid)
    done_payload = next(p for name, p in events if name == "done")
    saved_payload = next(p for name, p in events if name == "saved")

    with app.app_context():
        msgs = list(ChatMessage.objects(conversation_id=cid).order_by("created_at"))
    assert len(msgs) == 1
    assert msgs[0].role == "assistant"
    assert msgs[0].text.strip() == done_payload["message"].strip()
    assert str(msgs[0].id) == saved_payload["assistant_message_id"]


def test_stream_error_event_on_generation_failure(client, make_user, auth_headers, monkeypatch):
    """A failure while producing the reply must surface as an `error` event,
    not a 500 or a hung connection."""
    monkeypatch.setattr(
        collect_service.smalltalk, "reply",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    headers = auth_headers(make_user())
    events = _stream(client, headers, "what is the capital of France?")
    kinds = [name for name, _ in events]
    assert "error" in kinds
    assert events[kinds.index("error")][1]["error"] == "generation_failed"
    # The failed turn must not have been persisted as a successful exchange.
    assert "done" not in kinds
