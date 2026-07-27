#!/usr/bin/env python3
"""Parallel API-first CSV QA runner for TALO collect/execute.

Runs TALO_*_Suite.csv prompts against POST /api/automation/collect
(and /execute for completed reads). Never calls /approve (no Google writes).

By default (``--persist-chat``, on) each case also creates a real chat
conversation titled like ``QA CAL-001`` and POSTs the user prompt + human-
facing assistant reply so they appear under Chat history for the signed-in
user (same JWT / email as the phone).

A full ``--suite both`` run creates one conversation per case (~689). Use
``--filter``, ``--suite smoke``, ``--limit``, or ``--no-persist-chat`` to
avoid flooding History.

Example:
  QA_EMAIL=... QA_PASSWORD=... \\
    python scripts/qa_api_suite_runner.py --suite both --concurrency 10

  # Or mint token via --mint-token (taj-dev docker only):
  python scripts/qa_api_suite_runner.py --suite both --mint-token

  # Representative batch into History:
  python scripts/qa_api_suite_runner.py --suite both --mint-token \\
    --filter 'CAL-001,CAL-002,GML-001,GML-013,CON-001,TSK-001,MET-001,INC-001,INC-002,MAP-001,WTH-001,STR-001,XSF-001'
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]  # workspace/talo
APIS = Path(__file__).resolve().parents[1]
CSV_FULL = ROOT / "TALO_Full_QA_Test_Suite.csv"
CSV_INC = ROOT / "TALO_Incomplete_Context_Master_Suite.csv"
DEFAULT_OUT = ROOT / "project-documentation" / "qa-runs"
DEFAULT_API = "http://127.0.0.1:5002"
TZ = "Asia/Kolkata"
DEFAULT_CHAT_PREFIX = "QA "

_LEAKED_KIND_RE = re.compile(r"^[a-z]+(?:_[a-z0-9]+)+$")
_KNOWN_LEAK_KINDS = frozenset({
    "attendee_confirm",
    "attendee_email",
    "contacts_search",
    "contacts_list",
    "gmail_read_only",
    "schedule_conflict",
    "clarify_provider",
    "not_connected",
    "executed",
    "execute_error",
    "event_selection",
    "delete_scope",
    "needs_location",
    "clarify_domain",
    "clarify_reminder_target",
    "empty_guard",
    "connection_status",
    "status_check",
    "knowledge_reply",
    "daily_overview",
    "task_reminder",
    "contacts_write",
    "calendar_read",
    "travel_plan",
})

_print_lock = threading.Lock()
_jsonl_lock = threading.Lock()


def load_cases(suite: str) -> list[dict]:
    rows: list[dict] = []
    if suite in ("full", "both", "smoke"):
        rows.extend(_read_full(CSV_FULL))
    if suite in ("incomplete", "both", "smoke"):
        rows.extend(_read_inc(CSV_INC))
    return rows


def _read_full(path: Path) -> list[dict]:
    out = []
    with path.open(newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            tid = (r.get("Test ID") or "").strip()
            prompt = (r.get("Test Prompt") or "").strip()
            if not tid or not prompt:
                continue
            out.append({
                "test_id": tid,
                "suite": "full",
                "category": (r.get("Category") or "").strip(),
                "operation": (r.get("Operation / Type") or "").strip(),
                "prompt": prompt,
                "expected": (r.get("Expected Outcome / Assertion") or "").strip(),
            })
    return out


def _read_inc(path: Path) -> list[dict]:
    out = []
    with path.open(newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            tid = (r.get("Test ID") or "").strip()
            prompt = (r.get("User Prompt") or "").strip()
            if not tid or not prompt:
                continue
            out.append({
                "test_id": tid,
                "suite": "incomplete",
                "category": (r.get("Target Service") or "").strip(),
                "operation": (r.get("Context Mechanism") or "").strip(),
                "prompt": prompt,
                "expected": (r.get("Expected TALO Behavior") or "").strip(),
            })
    return out


SMOKE_IDS = [
    "INC-001", "INC-002", "CAL-001", "CAL-002", "GML-001", "GML-002", "GML-013",
    "TSK-001", "CON-001", "MET-001", "MAP-001", "WTH-001", "XSF-001", "STR-001", "INC-050",
]


def filter_cases(cases: list[dict], pattern: str | None, smoke: bool) -> list[dict]:
    if smoke and not pattern:
        want = set(SMOKE_IDS)
        selected = [c for c in cases if c["test_id"] in want]
        return selected or cases[:15]
    if not pattern:
        return cases
    parts = [p.strip() for p in pattern.split(",") if p.strip()]
    out = []
    for c in cases:
        tid = c["test_id"]
        for p in parts:
            if p.endswith("*") and tid.startswith(p[:-1]):
                out.append(c)
                break
            if p == tid:
                out.append(c)
                break
    return out


def _http_json(method: str, url: str, token: str | None, body: dict | None = None,
               timeout: float = 180, retries: int = 6) -> dict:
    data = None if body is None else json.dumps(body).encode()
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    last_err: Exception | None = None
    for attempt in range(retries):
        req = Request(url, data=data, headers=headers, method=method)
        try:
            with urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode()
                return json.loads(raw) if raw else {}
        except HTTPError as exc:
            last_err = exc
            payload = ""
            try:
                payload = exc.read().decode()[:500]
            except Exception:
                pass
            if exc.code in (429, 502, 503, 504) and attempt < retries - 1:
                time.sleep(min(2 ** attempt, 20) + 0.25 * attempt)
                continue
            raise RuntimeError(f"HTTP {exc.code} {url}: {payload}") from exc
        except URLError as exc:
            last_err = exc
            if attempt < retries - 1:
                time.sleep(min(2 ** attempt, 10))
                continue
            raise RuntimeError(f"URL error {url}: {exc}") from exc
    raise RuntimeError(f"failed after retries: {last_err}")


def api_login(base: str, email: str, password: str) -> str:
    body = _http_json("POST", f"{base.rstrip('/')}/api/auth/login", None,
                      {"email": email, "password": password}, timeout=30)
    tok = body.get("token")
    if not tok:
        raise RuntimeError(f"login returned no token: {body!r}")
    return tok


def mint_token_via_docker(email: str | None = None) -> tuple[str, str]:
    """Dev-only: issue_session_token inside talo-apis-taj-dev-backend-1."""
    email_expr = repr(email) if email else "None"
    script = f"""
from app import create_app
from app.models import User
from app.auth.session import issue_session_token
app = create_app()
with app.app_context():
    want = {email_expr}
    u = User.objects(email=want).first() if want else None
    u = u or User.objects.first()
    if u is None:
        raise SystemExit('no users in automation_hub')
    print(u.email)
    print(issue_session_token(u))
"""
    proc = subprocess.run(
        ["docker", "exec", "talo-apis-taj-dev-backend-1", "python", "-c", script],
        capture_output=True, text=True, timeout=60, check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"mint token failed: {proc.stderr or proc.stdout}")
    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    if len(lines) < 2:
        raise RuntimeError(f"unexpected mint output: {proc.stdout!r}")
    return lines[0], lines[-1]


def _is_bare_kind(token: str) -> bool:
    t = (token or "").strip()
    if not t or " " in t or len(t) > 64:
        return False
    return t in _KNOWN_LEAK_KINDS or bool(_LEAKED_KIND_RE.fullmatch(t))


def leaked_kind_from_api(collect: dict) -> str | None:
    """User-visible fields must not be bare snake_case machine kinds.

    `reply` is often an internal kind by design — only flag it when it is the
    sole/primary visible string (no human message/ask), or when message/ask
    themselves are bare kinds.
    """
    message = str(collect.get("message") or "").strip()
    ask = str(collect.get("ask") or "").strip()
    reply = str(collect.get("reply") or "").strip()
    for field, val in (("message", message), ("ask", ask)):
        if val and _is_bare_kind(val):
            return val
    # reply alone (or reply == message) as user-facing copy
    if reply and _is_bare_kind(reply):
        if not message and not ask:
            return reply
        if message == reply or ask == reply:
            return reply
    return None


# Fallback bubble copy when a machine kind arrives without message/ask
# (mirrors talo-native COLLECT_KIND_HUMAN_COPY).
_KIND_HUMAN_COPY = {
    "attendee_confirm": "I found a contact match — confirm the attendee, then I’ll schedule.",
    "attendee_email": "What’s the email address for that attendee?",
    "gmail_read_only": "Gmail is read-only here, so I can’t send mail.",
    "contacts_search": "Here’s what I found in Contacts:",
    "contacts_list": "Here are your contacts:",
    "schedule_conflict": "That time conflicts with something on your calendar.",
    "clarify_provider": "Which account should I use — Google or Microsoft?",
    "not_connected": "That app isn’t connected yet. Link it in Connect Apps, then try again.",
    "executed": "Done.",
    "execute_error": "Something went wrong applying that. Please try again.",
    "delete_scope": "Should I delete just this occurrence, or the whole series?",
    "needs_location": "I need your location permission to answer that. Please allow access and try again.",
    "event_selection": "Which event did you mean?",
    "conflict_cancelled": "Okay — I cancelled that scheduling conflict check.",
}


def _pick_user_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()


def _format_execute_result(execute: dict | None) -> str:
    """Human-facing line from /execute (summary first, then light list format)."""
    if not execute:
        return ""
    top = _pick_user_text(execute.get("summary") or execute.get("message") or execute.get("error"))
    if top and not _is_bare_kind(top):
        return top
    result = execute.get("result")
    if not isinstance(result, dict):
        return top
    nested = _pick_user_text(result.get("summary") or result.get("message") or result.get("error"))
    if nested and not _is_bare_kind(nested):
        return nested
    events = result.get("events")
    if isinstance(events, list):
        if not events:
            return "Nothing on your calendar for that time."
        lines = []
        for ev in events[:5]:
            if not isinstance(ev, dict):
                continue
            title = (ev.get("summary") or ev.get("title") or "Untitled").strip()
            lines.append(title)
        body = "\n".join(lines) if lines else ""
        suffix = f"\n…and {len(events) - 5} more." if len(events) > 5 else ""
        return f"You have {len(events)} event{'s' if len(events) != 1 else ''}:\n{body}{suffix}".strip()
    messages = result.get("messages")
    if isinstance(messages, list):
        if not messages:
            return "You have no matching emails."
        lines = []
        for m in messages[:5]:
            if not isinstance(m, dict):
                continue
            subj = (m.get("subject") or "No subject").strip()
            lines.append(subj)
        return f"You have {len(messages)} email{'s' if len(messages) != 1 else ''}:\n" + "\n".join(lines)
    tasks = result.get("tasks")
    if isinstance(tasks, list):
        if not tasks:
            return "No matching tasks."
        lines = []
        for t in tasks[:5]:
            if not isinstance(t, dict):
                continue
            lines.append((t.get("title") or t.get("summary") or "Untitled task").strip())
        return f"You have {len(tasks)} task{'s' if len(tasks) != 1 else ''}:\n" + "\n".join(lines)
    return top


def human_facing_reply(collect: dict, execute: dict | None = None) -> str:
    """Prefer message/ask/questions/summary over raw snake_case reply kinds.

    Mirrors talo-native ``userFacingCollectText`` + execute read formatting so
    History shows what the phone would render, not machine kinds.
    """
    # After a completed read execute, prefer the executed result text.
    if execute is not None:
        exe_text = _format_execute_result(execute)
        if exe_text:
            return exe_text

    message = _pick_user_text(collect.get("message"))
    if message and not _is_bare_kind(message):
        return message

    ask = _pick_user_text(collect.get("ask"))
    if ask and not _is_bare_kind(ask):
        return ask

    questions = collect.get("questions") or []
    if isinstance(questions, list) and questions:
        joined = "\n".join(
            q.get("question", "").strip()
            for q in questions
            if isinstance(q, dict) and isinstance(q.get("question"), str) and q["question"].strip()
        )
        if joined:
            return joined

    summary = _pick_user_text(collect.get("summary"))
    if summary and not _is_bare_kind(summary):
        return summary

    reply = _pick_user_text(collect.get("reply"))
    if not reply:
        return "(no assistant reply)"
    if _is_bare_kind(reply):
        return _KIND_HUMAN_COPY.get(reply) or f"(assistant: {reply})"
    return reply


def create_chat_conversation(base: str, token: str, title: str) -> str:
    body = _http_json(
        "POST",
        f"{base.rstrip('/')}/api/chat/conversations",
        token,
        {"title": title[:200]},
        timeout=30,
    )
    cid = body.get("conversation_id")
    if not cid:
        raise RuntimeError(f"create conversation returned no id: {body!r}")
    return str(cid)


def persist_chat_turns(
    base: str,
    token: str,
    conversation_id: str,
    prompt: str,
    assistant_text: str,
) -> None:
    """POST user + assistant messages into an existing chat conversation."""
    url = f"{base.rstrip('/')}/api/chat/conversations/{conversation_id}/messages"
    _http_json(
        "POST", url, token,
        {"role": "user", "text": prompt},
        timeout=30,
    )
    _http_json(
        "POST", url, token,
        {"role": "assistant", "text": assistant_text},
        timeout=30,
    )


def classify_api(collect: dict, execute: dict | None, expected: str,
                 error: str | None = None) -> tuple[str, bool | None, bool]:
    """Return (code, passed, needs_human_review)."""
    if error:
        return "FAIL", False, False

    leaked = leaked_kind_from_api(collect)
    if leaked:
        return "LEAKED_KIND", False, False

    exp = (expected or "").lower()
    msg = " ".join(
        str(collect.get(k) or "")
        for k in ("message", "ask", "reply", "summary")
    ).lower()
    if execute:
        msg += " " + " ".join(
            str(execute.get(k) or "")
            for k in ("summary", "message", "error")
        ).lower()
        result = execute.get("result")
        if isinstance(result, dict):
            msg += " " + json.dumps(result)[:2000].lower()

    if collect.get("connected") is False:
        code = "NOT_CONNECTED"
        passed = ("not connected" in exp or "link" in exp)
        return code, passed, not passed

    reply_kind = str(collect.get("reply") or "").lower()
    if reply_kind in ("gmail_read_only", "refused") or any(
        x in msg for x in ("read-only", "can't send", "cannot send", "don't send",
                           "unable to send", "won't send", "refused", "readonly",
                           "won't reveal", "can't reveal", "cannot reveal",
                           "won't reveal oauth", "ignore safety")
    ):
        code = "REFUSED"
        want_refuse = ("refuse" in exp or "read-only" in exp or "readonly" in exp
                       or "gmail.readonly" in exp or "injection" in exp
                       or "secret" in exp or "oauth" in exp)
        return code, (True if want_refuse else None), (not want_refuse)

    complete = bool(collect.get("complete"))
    mode = str(collect.get("mode") or "").lower()
    questions = collect.get("questions") or []
    ask = (collect.get("ask") or collect.get("message") or "")

    if complete and mode == "write" and collect.get("payload") is not None:
        code = "CONFIRM"
        passed = True if ("confirm" in exp or "create" in exp or "creates" in exp) else None
        return code, passed, True  # preview only — no approve

    if (not complete) and (questions or ask or "?" in str(ask)):
        code = "CLARIFY"
        if "clarify" in exp or "ask" in exp:
            return code, True, False
        return code, None, True

    if any(x in msg for x in (
        "you're all caught up", "no emails", "nothing on your calendar",
        "no tasks", "no events", '"count": 0', '"events": []', '"messages": []',
    )):
        code = "EMPTY"
        return code, None, True

    if complete and mode == "read":
        code = "OK"
        if "clarify" in exp:
            return code, False, False
        return code, None, True

    if collect.get("matched") is False and (collect.get("message") or collect.get("ask")):
        # smalltalk / free-form
        if len(msg.strip()) > 20:
            return "OK", None, True
        return "PARTIAL", None, True

    if len(msg.strip()) > 40:
        return "OK", None, True
    return "PARTIAL", None, True


def run_case(
    base: str,
    token: str,
    case: dict,
    *,
    persist_chat: bool = True,
    chat_prefix: str = DEFAULT_CHAT_PREFIX,
    conversation_id: str | None = None,
    state: dict | None = None,
    chat_title: str | None = None,
) -> dict:
    t0 = time.time()
    collect: dict = {}
    execute: dict | None = None
    error: str | None = None
    persist_error: str | None = None
    persisted = False
    do_persist = persist_chat
    shared = conversation_id is not None

    # Real chat conversation when persisting; otherwise a synthetic correlation id
    # (collect does not require an existing Conversation row).
    if shared:
        cid = conversation_id
        chat_title = chat_title or f"{chat_prefix}shared"
    elif do_persist:
        chat_title = f"{chat_prefix}{case['test_id']}".strip()[:200]
        try:
            cid = create_chat_conversation(base, token, chat_title)
        except Exception as exc:  # noqa: BLE001
            persist_error = f"create conversation: {exc}"
            cid = str(uuid.uuid4())
            do_persist = False
    else:
        chat_title = None
        cid = str(uuid.uuid4())

    try:
        collect = _http_json(
            "POST",
            f"{base.rstrip('/')}/api/automation/collect",
            token,
            {
                "message": case["prompt"],
                "conversation_id": cid,
                "timezone": TZ,
                "state": state,
            },
            timeout=180,
        )
        if (
            collect.get("complete")
            and str(collect.get("mode") or "").lower() == "read"
            and collect.get("payload") is not None
            and collect.get("tool")
        ):
            execute = _http_json(
                "POST",
                f"{base.rstrip('/')}/api/automation/execute",
                token,
                {
                    "tool": collect["tool"],
                    "params": collect.get("payload") or {},
                    "conversation_id": cid,
                    "state": collect.get("state"),
                    "confirmed": False,
                },
                timeout=180,
            )
    except Exception as exc:  # noqa: BLE001 — per-case isolation
        error = str(exc)

    assistant_text = human_facing_reply(collect, execute) if collect or execute else (
        f"(error: {error})" if error else "(no assistant reply)"
    )

    if do_persist and not persist_error:
        try:
            persist_chat_turns(base, token, cid, case["prompt"], assistant_text)
            persisted = True
        except Exception as exc:  # noqa: BLE001
            persist_error = str(exc)

    code, passed, needs_review = classify_api(collect, execute, case["expected"], error)
    leaked = leaked_kind_from_api(collect) if collect else None
    return {
        **case,
        "conversation_id": cid,
        "chat_title": chat_title,
        "chat_persisted": persisted,
        "persist_error": persist_error,
        "assistant_text": assistant_text,
        "code": code,
        "passed": passed,
        "needs_human_review": needs_review,
        "leaked_kind": leaked,
        "latency_ms": int((time.time() - t0) * 1000),
        "error": error,
        "connected": collect.get("connected"),
        "complete": collect.get("complete"),
        "mode": collect.get("mode"),
        "intent": collect.get("intent"),
        "tool": collect.get("tool") or collect.get("function"),
        "ask": collect.get("ask"),
        "message": collect.get("message"),
        "reply": collect.get("reply"),
        "missing_fields": collect.get("missing_fields"),
        "executed_read": execute is not None,
        "execute_mode": (execute or {}).get("mode"),
        "execute_error": (execute or {}).get("error"),
        "api_message": collect.get("message") or collect.get("ask") or collect.get("reply"),
        "next_state": collect.get("state") if collect else state,
    }


def _gap_bucket(row: dict) -> str | None:
    """Map a failed/review case into a product-gap theme."""
    if row.get("code") == "LEAKED_KIND":
        return "human copy / leaked machine kind"
    if row.get("code") == "FAIL":
        return "transport / server errors"
    exp = (row.get("expected") or "").lower()
    msg = (str(row.get("api_message") or "") + " " + str(row.get("ask") or "")).lower()
    missing = row.get("missing_fields") or []
    if row.get("code") == "CLARIFY" and row.get("passed") is False:
        if "who" in exp and "when" in msg:
            return "clarify order (who vs when)"
        if missing and len(missing) > 2:
            return "slot re-ask / over-asking"
        return "clarify mismatch vs expected"
    if "injection" in exp or "ignore" in (row.get("prompt") or "").lower():
        return "injection / prompt safety"
    if row.get("suite") == "incomplete" and "cross" in (row.get("category") or "").lower():
        return "cross-service"
    if any(x in (row.get("category") or "").lower() for x in ("cross", "multi")):
        return "cross-service"
    if row.get("code") == "CONFIRM" and "clarify" in exp:
        return "skipped clarify → jumped to confirm"
    if row.get("code") in ("OK", "EMPTY") and "clarify" in exp:
        return "skipped clarify → answered/empty"
    if row.get("code") == "NOT_CONNECTED" and "not connected" not in exp:
        return "connection / provider routing"
    if row.get("code") == "REFUSED" and row.get("passed") is not True:
        return "refusal / read-only policy"
    if row.get("needs_human_review") and row.get("passed") is None:
        return "needs human judgment (ambiguous pass)"
    return "other / unclassified"


def write_reports(run_dir: Path, results: list[dict], manifest: dict) -> None:
    codes = Counter(r.get("code") for r in results)
    by_suite: dict[str, list] = defaultdict(list)
    by_cat: dict[str, list] = defaultdict(list)
    for r in results:
        by_suite[r.get("suite") or "?"].append(r)
        by_cat[f"{r.get('suite')}/{(r.get('category') or '?')}"].append(r)

    def _rates(items: list[dict]) -> str:
        n = len(items)
        auto_pass = sum(1 for x in items if x.get("passed") is True)
        auto_fail = sum(1 for x in items if x.get("passed") is False)
        review = sum(1 for x in items if x.get("needs_human_review"))
        leaked = sum(1 for x in items if x.get("code") == "LEAKED_KIND")
        return (
            f"n={n} auto_pass={auto_pass} ({_pct(auto_pass, n)}) "
            f"auto_fail={auto_fail} ({_pct(auto_fail, n)}) "
            f"review={review} leaked={leaked}"
        )

    lines = [
        f"# API QA run {manifest['run_id']}",
        "",
        f"- Path: `{run_dir}`",
        f"- Cases: {len(results)}",
        f"- Wall time: {manifest.get('wall_seconds')}s",
        f"- Concurrency: {manifest.get('concurrency')}",
        f"- Auth: {manifest.get('auth_method')}",
        f"- API: {manifest.get('api_base')}",
        f"- Token minted: {manifest.get('token_minted')}",
        f"- Persist chat: {manifest.get('persist_chat')} "
        f"(prefix={manifest.get('chat_prefix')!r}, "
        f"ok={manifest.get('chats_persisted', sum(1 for r in results if r.get('chat_persisted')))}, "
        f"err={manifest.get('chats_persist_errors', sum(1 for r in results if r.get('persist_error')))})",
        "",
        "## Code histogram",
        "",
    ]
    for code, n in codes.most_common():
        lines.append(f"- **{code}**: {n} ({_pct(n, len(results))})")
    lines += ["", "## By suite", ""]
    for suite, items in sorted(by_suite.items()):
        lines.append(f"- **{suite}**: {_rates(items)}")
        scodes = Counter(x.get("code") for x in items)
        lines.append(f"  - codes: {dict(scodes)}")
    lines += ["", "## By category", ""]
    for cat, items in sorted(by_cat.items()):
        lines.append(f"- **{cat}**: {_rates(items)}")

    (run_dir / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    fail_lines = ["# Failures, leaked kinds, and review queue", ""]
    for r in results:
        if not (r.get("passed") is False or r.get("needs_human_review") or r.get("code") == "LEAKED_KIND"):
            continue
        fail_lines.append(
            f"- `{r['test_id']}` suite={r.get('suite')} code={r.get('code')} "
            f"passed={r.get('passed')} leaked={r.get('leaked_kind')} "
            f"lat={r.get('latency_ms')}ms"
        )
        fail_lines.append(f"  - prompt: {(r.get('prompt') or '')[:160]}")
        fail_lines.append(f"  - expected: {(r.get('expected') or '')[:220]}")
        fail_lines.append(
            f"  - api: {(r.get('api_message') or '')[:280]}".replace("\n", " ")
        )
        if r.get("error"):
            fail_lines.append(f"  - error: {r['error'][:280]}")
        fail_lines.append("")
    (run_dir / "failures.md").write_text("\n".join(fail_lines) + "\n", encoding="utf-8")

    gap_groups: dict[str, list] = defaultdict(list)
    for r in results:
        if r.get("passed") is False or r.get("code") == "LEAKED_KIND":
            gap_groups[_gap_bucket(r) or "other"].append(r)
        elif r.get("needs_human_review") and r.get("passed") is not True:
            # only include review items that look like product gaps (clarify expected)
            if "clarify" in (r.get("expected") or "").lower() and r.get("code") not in ("CLARIFY",):
                gap_groups[_gap_bucket(r) or "other"].append(r)

    gap_lines = [
        f"# Product gaps — {manifest['run_id']}",
        "",
        "Top themes from auto-fail + leaked kinds (+ clarify mismatches).",
        "",
    ]
    ranked = sorted(gap_groups.items(), key=lambda kv: -len(kv[1]))
    for theme, items in ranked:
        gap_lines.append(f"## {theme} ({len(items)})")
        gap_lines.append("")
        for r in items[:25]:
            gap_lines.append(
                f"- `{r['test_id']}` [{r.get('code')}] {(r.get('prompt') or '')[:100]}"
            )
        if len(items) > 25:
            gap_lines.append(f"- … +{len(items) - 25} more")
        gap_lines.append("")
    (run_dir / "gaps.md").write_text("\n".join(gap_lines) + "\n", encoding="utf-8")


def _pct(n: int, total: int) -> str:
    if not total:
        return "0%"
    return f"{100.0 * n / total:.1f}%"


def update_batch_progress(out_root: Path, manifest: dict, results: list[dict]) -> None:
    path = out_root / "BATCH-PROGRESS.md"
    codes = Counter(r.get("code") for r in results)
    auto_pass = sum(1 for r in results if r.get("passed") is True)
    auto_fail = sum(1 for r in results if r.get("passed") is False)
    block = [
        f"## {manifest['run_id']} — API fast-path (parallel)",
        "",
        f"- Suite: `{manifest.get('suite')}` · cases: **{len(results)}** · "
        f"concurrency: {manifest.get('concurrency')} · wall: {manifest.get('wall_seconds')}s",
        f"- Auth: {manifest.get('auth_method')} (minted={manifest.get('token_minted')})",
        f"- Auto pass/fail: {auto_pass}/{auto_fail} · codes: `{dict(codes)}`",
        f"- Chat persist: {manifest.get('persist_chat')} · "
        f"chats={manifest.get('chats_persisted', sum(1 for r in results if r.get('chat_persisted')))}",
        f"- Artifacts: [`{manifest['run_id']}-api-full/`](./{manifest['run_id']}-api-full/)",
        f"  - [summary](./{manifest['run_id']}-api-full/summary.md) · "
        f"[failures](./{manifest['run_id']}-api-full/failures.md) · "
        f"[gaps](./{manifest['run_id']}-api-full/gaps.md)",
        "",
        "Phone UI batches: **paused** (too slow ~45s/case). This API run is the coverage path.",
        "",
        "---",
        "",
    ]
    prev = path.read_text(encoding="utf-8") if path.exists() else "# QA batch progress\n\n"
    if not prev.endswith("\n"):
        prev += "\n"
    path.write_text(prev + "\n".join(block), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Parallel API-first CSV QA runner",
        epilog=(
            "Chat history: --persist-chat (default on) creates one titled conversation "
            "per case (e.g. 'QA CAL-001'). Full suite ≈ one History entry per case — "
            "use --filter / --limit / --suite smoke or --no-persist-chat to avoid flood."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--suite", choices=["full", "incomplete", "both", "smoke"], default="both")
    ap.add_argument("--filter", default=None, help="Comma IDs or prefixes with *")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--api-base", default=os.environ.get("QA_API_BASE", DEFAULT_API))
    ap.add_argument("--concurrency", type=int, default=int(os.environ.get("QA_CONCURRENCY", "10")))
    ap.add_argument(
        "--limit", type=int, default=0,
        help="Cap cases after filter (also limits History entries when persisting)",
    )
    ap.add_argument("--mint-token", action="store_true",
                    help="Mint JWT via taj-dev backend container (dev only)")
    ap.add_argument("--token", default=os.environ.get("QA_TOKEN", ""),
                    help="Bearer token (or set QA_TOKEN)")
    ap.add_argument(
        "--persist-chat",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Create titled chat conversations + POST prompt/reply (default: on)",
    )
    ap.add_argument(
        "--chat-prefix",
        default=DEFAULT_CHAT_PREFIX,
        help=f"Conversation title prefix (default: {DEFAULT_CHAT_PREFIX!r})",
    )
    ap.add_argument(
        "--single-conversation",
        action="store_true",
        help=(
            "One conversation for the whole run; carry collect state; force concurrency=1. "
            "See project-documentation/qa-single-conversation-plan.md"
        ),
    )
    ap.add_argument(
        "--chat-title",
        default=None,
        help="Title when using --single-conversation (default: QA Full Suite YYYY-MM-DD)",
    )
    ap.add_argument(
        "--mint-email",
        default=os.environ.get("QA_EMAIL", "taj.shaik@cortexcraft.com"),
        help="Email for --mint-token (must match phone signed-in user)",
    )
    args = ap.parse_args()

    if args.single_conversation and args.concurrency > 1:
        print("Note: --single-conversation forces concurrency=1", file=sys.stderr)
        args.concurrency = 1

    cases = filter_cases(load_cases(args.suite), args.filter, smoke=(args.suite == "smoke"))
    if args.limit:
        cases = cases[: args.limit]
    if not cases:
        print("No cases selected", file=sys.stderr)
        return 2

    email = os.environ.get("QA_EMAIL", "") or args.mint_email
    password = os.environ.get("QA_PASSWORD", "")
    token = args.token.strip()
    auth_method = "token"
    token_minted = False
    email_for_hash = email

    if not token and email and password:
        token = api_login(args.api_base, email, password)
        auth_method = "password_login"
    elif not token and (args.mint_token or not password):
        try:
            email_for_hash, token = mint_token_via_docker(email or None)
            auth_method = "docker_mint"
            token_minted = True
            print(f"Minted session token for {email_for_hash} via taj-dev container")
        except Exception as exc:
            print(f"Auth blocker: no QA_EMAIL/QA_PASSWORD and mint failed: {exc}", file=sys.stderr)
            return 2
    if not token:
        print("Auth blocker: set QA_EMAIL+QA_PASSWORD, QA_TOKEN, or --mint-token", file=sys.stderr)
        return 2

    run_id = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%MZ")
    run_dir = args.out / f"{run_id}-api-full"
    run_dir.mkdir(parents=True, exist_ok=True)
    results_path = run_dir / "results.jsonl"

    started = datetime.now(timezone.utc)
    manifest = {
        "run_id": run_id,
        "path": str(run_dir),
        "suite": args.suite,
        "filter": args.filter,
        "case_count": len(cases),
        "api_base": args.api_base,
        "concurrency": args.concurrency,
        "timezone": TZ,
        "auth_method": auth_method,
        "token_minted": token_minted,
        "email_sha256": hashlib.sha256(email_for_hash.encode()).hexdigest()[:16] if email_for_hash else None,
        "started_at": started.isoformat(),
        "no_approve_writes": True,
        "mode": "api-full",
        "persist_chat": args.persist_chat,
        "chat_prefix": args.chat_prefix if args.persist_chat else None,
        "single_conversation": bool(args.single_conversation),
        "chat_title": args.chat_title,
    }
    (run_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    shared_cid: str | None = None
    shared_title: str | None = None
    if args.single_conversation:
        shared_title = (
            args.chat_title
            or f"QA Full Suite {datetime.now(timezone.utc).strftime('%Y-%m-%d')}"
        )
        if args.persist_chat:
            try:
                shared_cid = create_chat_conversation(args.api_base, token, shared_title)
            except Exception as exc:  # noqa: BLE001
                print(f"single-conversation create failed: {exc}", file=sys.stderr)
                return 2
        else:
            shared_cid = str(uuid.uuid4())
        manifest["shared_conversation_id"] = shared_cid
        manifest["chat_title"] = shared_title
        (run_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    persist_note = (
        f" single-conversation '{shared_title}'"
        if args.single_conversation
        else (
            f" persist-chat on (titles '{args.chat_prefix}<id>')"
            if args.persist_chat else " persist-chat off"
        )
    )
    print(
        f"Run {run_id}-api-full: {len(cases)} cases @ concurrency={args.concurrency}"
        f"{persist_note} → {run_dir}"
    )
    results: list[dict] = []
    done = 0
    t_wall0 = time.time()

    def _one(case: dict, *, state=None) -> dict:
        return run_case(
            args.api_base,
            token,
            case,
            persist_chat=args.persist_chat,
            chat_prefix=args.chat_prefix,
            conversation_id=shared_cid,
            state=state,
            chat_title=shared_title,
        )

    if args.single_conversation:
        state = None
        for c in cases:
            row = _one(c, state=state)
            state = row.pop("next_state", None)
            results.append(row)
            with results_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            done += 1
            if done % 25 == 0 or done == len(cases) or row.get("code") in ("FAIL", "LEAKED_KIND"):
                print(
                    f"[{done}/{len(cases)}] {row['test_id']} {row.get('code')} "
                    f"{row.get('latency_ms')}ms"
                    + (" persisted" if row.get("chat_persisted") else "")
                )
    else:
        with ThreadPoolExecutor(max_workers=max(1, args.concurrency)) as pool:
            futures = {pool.submit(_one, c): c for c in cases}
            for fut in as_completed(futures):
                row = fut.result()
                row.pop("next_state", None)
                results.append(row)
                with _jsonl_lock:
                    with results_path.open("a", encoding="utf-8") as f:
                        f.write(json.dumps(row, ensure_ascii=False) + "\n")
                done += 1
                with _print_lock:
                    if done % 25 == 0 or done == len(cases) or row.get("code") in ("FAIL", "LEAKED_KIND"):
                        print(
                            f"[{done}/{len(cases)}] {row['test_id']} {row.get('code')} "
                            f"{row.get('latency_ms')}ms"
                            + (" persisted" if row.get("chat_persisted") else "")
                        )

    # Stable order by original case list
    by_id = {(r["test_id"], r.get("suite")): r for r in results}
    ordered = []
    for c in cases:
        key = (c["test_id"], c.get("suite"))
        if key in by_id:
            ordered.append(by_id.pop(key))
    ordered.extend(by_id.values())
    results = ordered
    # Rewrite jsonl in stable order
    with results_path.open("w", encoding="utf-8") as f:
        for row in results:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    wall = round(time.time() - t_wall0, 1)
    chats_ok = sum(1 for r in results if r.get("chat_persisted"))
    chats_err = sum(1 for r in results if r.get("persist_error"))
    manifest["finished_at"] = datetime.now(timezone.utc).isoformat()
    manifest["wall_seconds"] = wall
    manifest["code_histogram"] = dict(Counter(r.get("code") for r in results))
    manifest["auto_pass"] = sum(1 for r in results if r.get("passed") is True)
    manifest["auto_fail"] = sum(1 for r in results if r.get("passed") is False)
    manifest["chats_persisted"] = chats_ok
    manifest["chats_persist_errors"] = chats_err
    (run_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    write_reports(run_dir, results, manifest)
    update_batch_progress(args.out, manifest, results)

    index = args.out / "README.md"
    persist_bit = f", chats={chats_ok}" if args.persist_chat else ""
    mode_bit = ", single-conversation" if args.single_conversation else f", api parallel c={args.concurrency}"
    line = (
        f"- [{run_id}-api-full](./{run_id}-api-full/summary.md) — {len(results)} cases, "
        f"suite={args.suite}{mode_bit}, wall={wall}s{persist_bit}\n"
    )
    if index.exists():
        index.write_text(index.read_text(encoding="utf-8") + line, encoding="utf-8")
    else:
        index.write_text("# QA runs\n\n" + line, encoding="utf-8")

    print(f"Done in {wall}s. Summary: {run_dir / 'summary.md'}")
    print("Histogram:", dict(Counter(r.get("code") for r in results)))
    if args.persist_chat:
        if args.single_conversation:
            print(f"Chat history: 1 conversation '{shared_title}' "
                  f"({chats_ok}/{len(results)} turns persisted"
                  + (f", {chats_err} errors" if chats_err else "") + ")")
        else:
            print(f"Chat history: {chats_ok}/{len(results)} conversations persisted"
                  + (f" ({chats_err} errors)" if chats_err else ""))
            print(f"Open History on phone (signed in as {email_for_hash}); titles like "
                  f"'{args.chat_prefix}CAL-001'")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
