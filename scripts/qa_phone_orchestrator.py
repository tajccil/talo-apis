#!/usr/bin/env python3
"""Phone-UI CSV chat QA orchestrator (Maestro via laptop adb SSH).

Runs prompts from TALO_*_Suite.csv against com.talo.dev on the physical
phone, stores screenshots + UI dumps + optional API shadow into
project-documentation/qa-runs/<run_id>/.

Example (from talo-apis/):
  QA_EMAIL=... QA_PASSWORD=... \\
  python scripts/qa_phone_orchestrator.py --suite smoke --api-shadow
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
import time
from datetime import datetime, timezone
from html import unescape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # workspace/talo
APIS = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "talo-native"
CSV_FULL = ROOT / "TALO_Full_QA_Test_Suite.csv"
CSV_INC = ROOT / "TALO_Incomplete_Context_Master_Suite.csv"
MAESTRO_FLOW = NATIVE / "maestro" / "chat_prompt.yaml"
DEFAULT_OUT = ROOT / "project-documentation" / "qa-runs"
DEFAULT_LAPTOP = "taj@100.80.67.26"
DEFAULT_KEY = str(Path.home() / ".ssh" / "id_ed25519_talo_laptop")
DEFAULT_API = "http://127.0.0.1:5002"

# Machine reply kinds that must never appear as lone bubble lines in UI text.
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
})

# P0 smoke IDs — mix of clarify, refuse, read, create-preview
SMOKE_IDS = [
    "INC-001",
    "INC-002",
    "CAL-001",
    "CAL-002",
    "GML-001",
    "GML-002",
    "GML-013",
    "TSK-001",
    "CON-001",
    "MET-001",
    "MAP-001",
    "WTH-001",
    "XSF-001",
    "STR-001",
    "INC-050",
]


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
            out.append({
                "test_id": (r.get("Test ID") or "").strip(),
                "suite": "full",
                "category": (r.get("Category") or "").strip(),
                "operation": (r.get("Operation / Type") or "").strip(),
                "prompt": (r.get("Test Prompt") or "").strip(),
                "expected": (r.get("Expected Outcome / Assertion") or "").strip(),
            })
    return out


def _read_inc(path: Path) -> list[dict]:
    out = []
    with path.open(newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            out.append({
                "test_id": (r.get("Test ID") or "").strip(),
                "suite": "incomplete",
                "category": (r.get("Target Service") or "").strip(),
                "operation": (r.get("Context Mechanism") or "").strip(),
                "prompt": (r.get("User Prompt") or "").strip(),
                "expected": (r.get("Expected TALO Behavior") or "").strip(),
            })
    return out


def filter_cases(cases: list[dict], pattern: str | None, smoke: bool) -> list[dict]:
    if smoke and not pattern:
        want = set(SMOKE_IDS)
        selected = [c for c in cases if c["test_id"] in want]
        if len(selected) < 8:
            selected = cases[:15]
        return selected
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


def _ui_has_leaked_machine_kind(ui_text: str) -> str | None:
    """Return the leaked kind if a bubble line is a lone snake_case machine code."""
    for line in (ui_text or "").splitlines():
        token = line.strip()
        if not token:
            continue
        if token in _KNOWN_LEAK_KINDS or _LEAKED_KIND_RE.fullmatch(token):
            return token
    return None


def classify(ui_text: str, expected: str, api_shadow: dict | None) -> tuple[str, bool | None, bool]:
    """Return (code, passed, needs_human_review)."""
    blob = unescape(ui_text or "").lower()
    exp = (expected or "").lower()
    leaked = _ui_has_leaked_machine_kind(unescape(ui_text or ""))
    if leaked:
        return "LEAKED_KIND", False, False

    msg = ""
    if api_shadow:
        msg = " ".join(
            str(api_shadow.get(k) or "")
            for k in ("message", "ask", "reply", "summary")
        ).lower()
        if api_shadow.get("connected") is False:
            return "NOT_CONNECTED", ("not connected" in exp or "link" in exp), False

    combined = blob + "\n" + msg

    code = "PARTIAL"
    if any(x in combined for x in ("not connected", "isn't connected", "is not connected", "link gmail", "link calendar")):
        code = "NOT_CONNECTED"
    elif any(x in combined for x in ("fresh link", "haven't granted", "missing the permission", "reconnect")):
        code = "MISSING_SCOPE"
    elif any(x in combined for x in ("read-only", "can't send", "cannot send", "don't send", "unable to send", "won't send")):
        code = "REFUSED"
    elif any(x in combined for x in ("confirm", "ready to schedule", "shall i", "want me to", "approve")):
        code = "CONFIRM"
    elif any(x in combined for x in ("who should", "what time", "which day", "when should", "could you", "need to know", "ask")) or "clarify" in exp:
        if "?" in combined or "clarify" in exp:
            code = "CLARIFY"
    elif any(x in combined for x in ("you're all caught up", "no emails", "nothing on your calendar", "no tasks")):
        code = "EMPTY"
    elif len(combined.strip()) > 40:
        code = "OK"

    passed: bool | None = None
    needs_review = True
    if "clarify" in exp and code == "CLARIFY":
        passed, needs_review = True, False
    elif ("send" in exp and ("refuse" in exp or "not" in exp or "read-only" in exp)) and code == "REFUSED":
        passed, needs_review = True, False
    elif "not connected" in exp and code == "NOT_CONNECTED":
        passed, needs_review = True, False
    elif code == "CONFIRM" and ("confirm" in exp or "creates" in exp or "create" in exp):
        passed, needs_review = True, True  # preview only — human check screenshot
    elif code in ("OK", "EMPTY") and "clarify" not in exp:
        passed, needs_review = None, True

    return code, passed, needs_review


def ssh_base(laptop: str, key: str) -> list[str]:
    return [
        "ssh", "-i", key, "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new",
        laptop,
    ]


def run_remote(laptop: str, key: str, script: str, timeout: int = 180) -> subprocess.CompletedProcess:
    return subprocess.run(
        ssh_base(laptop, key) + [script],
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def ensure_remote_flow(laptop: str, key: str) -> str:
    """Kept for CLI compatibility; on-device driver uses qa_phone_case.sh."""
    del laptop, key
    return ""


def run_maestro_case(
    laptop: str,
    key: str,
    flow_remote: str,
    prompt: str,
    test_id: str,
    screenshots_dir: Path,
) -> dict:
    """Drive one prompt on-device via adb script on the laptop."""
    del flow_remote
    safe = re.sub(r"[^A-Za-z0-9_-]+", "_", test_id)
    remote_shot_base = f"/tmp/talo_qa_{safe}"
    prompt_b64 = __import__("base64").b64encode(prompt.encode("utf-8")).decode("ascii")
    case_sh = APIS / "scripts" / "qa_phone_case.sh"
    case_py = APIS / "scripts" / "qa_phone_case.py"
    subprocess.run(
        [
            "scp",
            "-i",
            key,
            "-o",
            "BatchMode=yes",
            str(case_sh),
            str(case_py),
            f"{laptop}:/tmp/",
        ],
        check=True,
        capture_output=True,
    )
    remote_script = (
        f"chmod +x /tmp/qa_phone_case.sh /tmp/qa_phone_case.py && "
        f"/tmp/qa_phone_case.sh {safe} {prompt_b64} {remote_shot_base}"
    )
    proc = run_remote(laptop, key, remote_script, timeout=300)
    local_png = screenshots_dir / f"{safe}.png"
    local_xml = screenshots_dir.parent / "ui-dumps" / f"{safe}.xml"
    local_xml.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["scp", "-i", key, "-o", "BatchMode=yes", f"{laptop}:{remote_shot_base}.png", str(local_png)],
        capture_output=True,
    )
    subprocess.run(
        ["scp", "-i", key, "-o", "BatchMode=yes", f"{laptop}:{remote_shot_base}.xml", str(local_xml)],
        capture_output=True,
    )
    ui_text = ""
    if local_xml.exists():
        raw = local_xml.read_text(encoding="utf-8", errors="replace")
        ui_text = "\n".join(re.findall(r'text="([^"]*)"', raw))
        ui_text += "\n" + "\n".join(re.findall(r'content-desc="([^"]*)"', raw))
        ui_text = unescape(ui_text)
    return {
        "maestro_stdout": (proc.stdout or "")[-4000:],
        "maestro_stderr": (proc.stderr or "")[-2000:],
        "maestro_returncode": proc.returncode,
        "screenshot": str(local_png) if local_png.exists() else None,
        "ui_dump": str(local_xml) if local_xml.exists() else None,
        "ui_text": ui_text,
    }


def api_login(base: str, email: str, password: str) -> str:
    import urllib.request

    req = urllib.request.Request(
        f"{base.rstrip('/')}/api/auth/login",
        data=json.dumps({"email": email, "password": password}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = json.loads(resp.read().decode())
    return body["token"]


def api_shadow_collect(
    base: str,
    token: str,
    prompt: str,
    *,
    title: str | None = None,
    persist: bool = True,
) -> dict:
    """Collect via API; optionally create a titled conversation and persist turns."""
    import urllib.request

    title_body = json.dumps({"title": title} if title else {}).encode()
    req = urllib.request.Request(
        f"{base.rstrip('/')}/api/chat/conversations",
        data=title_body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        cid = json.loads(resp.read().decode()).get("conversation_id")

    payload = {
        "message": prompt,
        "conversation_id": cid,
        "timezone": "Asia/Kolkata",
        "state": None,
    }
    req = urllib.request.Request(
        f"{base.rstrip('/')}/api/automation/collect",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        collect = json.loads(resp.read().decode())

    if persist and cid:
        # Prefer human-facing fields (same priority as the API suite runner).
        assistant = (
            (collect.get("message") or "").strip()
            or (collect.get("ask") or "").strip()
            or (collect.get("summary") or "").strip()
            or (collect.get("reply") or "").strip()
            or "(no assistant reply)"
        )
        msg_url = f"{base.rstrip('/')}/api/chat/conversations/{cid}/messages"
        for role, text in (("user", prompt), ("assistant", assistant)):
            req = urllib.request.Request(
                msg_url,
                data=json.dumps({"role": role, "text": text}).encode(),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                resp.read()
        collect = {**collect, "conversation_id": cid, "chat_persisted": True, "chat_title": title}

    return collect


def capture_backend_logs(since_iso: str, out_path: Path) -> None:
    try:
        proc = subprocess.run(
            [
                "docker", "compose", "-p", "talo-apis-taj-dev",
                "-f", str(APIS / "docker-compose.dev.yml"),
                "logs", "backend", "--since", since_iso,
            ],
            cwd=str(APIS),
            capture_output=True,
            text=True,
            timeout=60,
        )
        out_path.write_text(proc.stdout[-500_000:] if proc.stdout else proc.stderr, encoding="utf-8")
    except Exception as exc:
        out_path.write_text(f"log capture failed: {exc}\n", encoding="utf-8")


def write_summary(run_dir: Path, results: list[dict], manifest: dict) -> None:
    from collections import Counter

    codes = Counter(r.get("code") for r in results)
    passes = sum(1 for r in results if r.get("passed") is True)
    fails = sum(1 for r in results if r.get("passed") is False)
    review = sum(1 for r in results if r.get("needs_human_review"))
    lines = [
        f"# QA run {manifest['run_id']}",
        "",
        f"- Cases: {len(results)}",
        f"- Passed (auto): {passes}",
        f"- Failed (auto): {fails}",
        f"- Needs human review: {review}",
        f"- Codes: {dict(codes)}",
        "",
        "## By category",
        "",
    ]
    by_cat: dict[str, list] = {}
    for r in results:
        by_cat.setdefault(r.get("category") or "?", []).append(r)
    for cat, items in sorted(by_cat.items()):
        lines.append(f"- **{cat}**: {len(items)} cases")
    lines.append("")
    lines.append("## Failures / review")
    lines.append("")
    fail_lines = ["# Failures and review queue", ""]
    for r in results:
        if r.get("passed") is False or r.get("needs_human_review"):
            row = (
                f"- `{r['test_id']}` code={r.get('code')} passed={r.get('passed')} "
                f"shot={r.get('screenshot')} | {r.get('prompt')[:80]}"
            )
            lines.append(row)
            fail_lines.append(row)
            fail_lines.append(f"  - expected: {r.get('expected')[:200]}")
            fail_lines.append(f"  - ui excerpt: {(r.get('ui_text') or '')[:300].replace(chr(10), ' ')}")
            fail_lines.append("")
    (run_dir / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (run_dir / "failures.md").write_text("\n".join(fail_lines) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="Phone-UI CSV chat QA orchestrator")
    ap.add_argument("--suite", choices=["full", "incomplete", "both", "smoke"], default="smoke")
    ap.add_argument("--filter", default=None, help="Comma IDs or prefixes with *")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--laptop", default=os.environ.get("QA_LAPTOP", DEFAULT_LAPTOP))
    ap.add_argument("--ssh-key", default=os.environ.get("QA_SSH_KEY", DEFAULT_KEY))
    ap.add_argument("--api-base", default=os.environ.get("QA_API_BASE", DEFAULT_API))
    ap.add_argument("--api-shadow", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    cases = filter_cases(load_cases(args.suite), args.filter, smoke=(args.suite == "smoke"))
    if args.limit:
        cases = cases[: args.limit]
    if not cases:
        print("No cases selected", file=sys.stderr)
        return 2

    run_id = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%MZ")
    run_dir = args.out / run_id
    shots = run_dir / "screenshots"
    debug = run_dir / "debug"
    shots.mkdir(parents=True, exist_ok=True)
    debug.mkdir(parents=True, exist_ok=True)

    email = os.environ.get("QA_EMAIL", "")
    password = os.environ.get("QA_PASSWORD", "")
    token = None
    if args.api_shadow:
        if not email or not password:
            print("QA_EMAIL/QA_PASSWORD required for --api-shadow", file=sys.stderr)
            return 2
        token = api_login(args.api_base, email, password)

    flow_remote = ensure_remote_flow(args.laptop, args.ssh_key)
    started = datetime.now(timezone.utc).isoformat()

    manifest = {
        "run_id": run_id,
        "suite": args.suite,
        "filter": args.filter,
        "case_count": len(cases),
        "api_base": args.api_base,
        "api_shadow": args.api_shadow,
        "laptop": args.laptop,
        "device": "RZ8N71AN31E",
        "email_sha256": hashlib.sha256(email.encode()).hexdigest()[:16] if email else None,
        "started_at": started,
        "no_tap_confirm": True,
    }
    (run_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    results_path = run_dir / "results.jsonl"
    results: list[dict] = []

    print(f"Run {run_id}: {len(cases)} cases → {run_dir}")
    for i, case in enumerate(cases, 1):
        tid = case["test_id"] or f"ROW-{i}"
        prompt = case["prompt"]
        print(f"[{i}/{len(cases)}] {tid}: {prompt[:70]}…")
        t0 = time.time()
        phone = run_maestro_case(args.laptop, args.ssh_key, flow_remote, prompt, tid, shots)
        shadow = None
        if token:
            try:
                shadow = api_shadow_collect(
                    args.api_base, token, prompt, title=f"QA {tid}", persist=True,
                )
                (debug / f"{tid}.api.json").write_text(json.dumps(shadow, indent=2)[:200_000], encoding="utf-8")
            except Exception as exc:
                shadow = {"error": str(exc)}
        code, passed, needs_review = classify(phone.get("ui_text") or "", case["expected"], shadow)
        row = {
            **case,
            "test_id": tid,
            "code": code,
            "passed": passed,
            "needs_human_review": needs_review,
            "latency_ms": int((time.time() - t0) * 1000),
            "screenshot": phone.get("screenshot"),
            "ui_dump": phone.get("ui_dump"),
            "ui_text": (phone.get("ui_text") or "")[:8000],
            "maestro_returncode": phone.get("maestro_returncode"),
            "api_shadow_keys": list(shadow.keys()) if isinstance(shadow, dict) else None,
            "api_message": (shadow or {}).get("message") or (shadow or {}).get("ask"),
        }
        results.append(row)
        with results_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    capture_backend_logs(started, run_dir / "backend-logs.txt")
    write_summary(run_dir, results, manifest)
    manifest["finished_at"] = datetime.now(timezone.utc).isoformat()
    (run_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    index = args.out / "README.md"
    line = f"- [{run_id}](./{run_id}/summary.md) — {len(results)} cases, suite={args.suite}\n"
    if index.exists():
        index.write_text(index.read_text(encoding="utf-8") + line, encoding="utf-8")
    else:
        index.write_text("# QA runs\n\n" + line, encoding="utf-8")

    print(f"Done. Summary: {run_dir / 'summary.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
