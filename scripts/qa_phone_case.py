#!/usr/bin/env python3
"""Drive one chat prompt on the physical phone via adb.

Args: TEST_ID PROMPT_B64 OUT_BASE
OUT_BASE is a path prefix; writes OUT_BASE.png and OUT_BASE.xml.

Composer is multiline — never KEYCODE_ENTER (that inserts newlines).
UI dumps are single-line XML — never use the first bounds= on the file
(that is the root view). Match bounds on the Send message node only.
"""
from __future__ import annotations

import base64
import os
import re
import subprocess
import sys
import time

ADB = os.path.expanduser("~/Android/Sdk/platform-tools/adb")
PLACEHOLDERS = {"", "Ask TALO", "Ask Talo", "Message"}
# Send chrome is a small FAB-ish control; root dump bounds are ~full screen.
_SEND_MAX_EDGE = 400
_SEND_MIN_EDGE = 24
_SEND_MIN_TOP = 400


def adb(*args: str, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run([ADB, *args], capture_output=True, text=True, check=check)


def dump_ui() -> str:
    adb("shell", "uiautomator", "dump", "/sdcard/uidump.xml")
    r = adb("exec-out", "cat", "/sdcard/uidump.xml")
    if r.returncode != 0 or not r.stdout:
        r = adb("shell", "cat", "/sdcard/uidump.xml")
    return r.stdout or ""


def center(bounds: tuple[int, int, int, int]) -> tuple[int, int]:
    l, t, r, b = bounds
    return (l + r) // 2, (t + b) // 2


def tap(x: int, y: int) -> None:
    adb("shell", "input", "tap", str(x), str(y))


def _node_attrs(xml: str, content_desc: str) -> str | None:
    """Opening tag for a node with the given content-desc (attr order-agnostic)."""
    m = re.search(
        rf'<node\b[^>]*\bcontent-desc="{re.escape(content_desc)}"[^>]*>',
        xml,
    )
    return m.group(0) if m else None


def _bounds_from_tag(tag: str) -> tuple[int, int, int, int] | None:
    m = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', tag)
    if not m:
        return None
    return tuple(map(int, m.groups()))  # type: ignore[return-value]


def plausible_send_bounds(bounds: tuple[int, int, int, int]) -> bool:
    l, t, r, b = bounds
    w, h = r - l, b - t
    if w < _SEND_MIN_EDGE or h < _SEND_MIN_EDGE:
        return False
    if w > _SEND_MAX_EDGE or h > _SEND_MAX_EDGE:
        return False
    if t < _SEND_MIN_TOP:
        return False
    return True


def content_desc_bounds(xml: str, desc: str) -> tuple[int, int, int, int] | None:
    tag = _node_attrs(xml, desc)
    return _bounds_from_tag(tag) if tag else None


def send_bounds_enabled(xml: str) -> tuple[int, int, int, int] | None:
    tag = _node_attrs(xml, "Send message")
    if not tag or 'enabled="true"' not in tag:
        return None
    b = _bounds_from_tag(tag)
    if not b or not plausible_send_bounds(b):
        return None
    return b


def edit_bounds(xml: str) -> tuple[int, int, int, int] | None:
    m = re.search(
        r'<node\b[^>]*\bclass="android\.widget\.EditText"[^>]*>',
        xml,
    )
    return _bounds_from_tag(m.group(0)) if m else None


def _unescape_xml_text(s: str) -> str:
    return (
        s.replace("&#10;", "\n")
        .replace("&#13;", "\r")
        .replace("&amp;", "&")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", '"')
    )


def composer_text(xml: str) -> str:
    m = re.search(r'<node\b[^>]*\bclass="android\.widget\.EditText"[^>]*>', xml)
    if not m:
        return ""
    tm = re.search(r'text="([^"]*)"', m.group(0))
    return _unescape_xml_text(tm.group(1)) if tm else ""


def composer_empty(xml: str) -> bool:
    text = composer_text(xml).strip()
    return text in PLACEHOLDERS


def ensure_chat() -> str:
    xml = dump_ui()
    if "Send message" in xml:
        return xml
    b = content_desc_bounds(xml, "Add an event")
    if b:
        tap(*center(b))
        time.sleep(2)
        xml = dump_ui()
        if "Send message" in xml:
            return xml
    # Bottom-ish chat affordance fallback
    tap(540, 2200)
    time.sleep(1)
    xml = dump_ui()
    b = content_desc_bounds(xml, "Add an event")
    if b:
        tap(*center(b))
        time.sleep(2)
        xml = dump_ui()
    return xml


def clear_composer() -> None:
    adb(
        "shell",
        "bash",
        "-c",
        "for i in $(seq 1 160); do input keyevent 67; done",
    )


def type_prompt(prompt: str) -> None:
    safe = re.sub(r"[^A-Za-z0-9 .,?!@:/_'\-]", "", prompt)
    safe = safe.replace(" ", "%s")
    if safe:
        adb("shell", "input", "text", safe)


def tap_send(xml: str) -> bool:
    """Tap enabled Send only. Never KEYCODE_ENTER (multiline inserts newline)."""
    b = send_bounds_enabled(xml)
    if not b:
        return False
    x, y = center(b)
    tap(x, y)
    time.sleep(0.12)
    tap(x, y)
    return True


def main() -> int:
    if len(sys.argv) != 4:
        print("usage: qa_phone_case.py TEST_ID PROMPT_B64 OUT_BASE", file=sys.stderr)
        return 2
    test_id, prompt_b64, out_base = sys.argv[1], sys.argv[2], sys.argv[3]
    prompt = base64.b64decode(prompt_b64).decode("utf-8", errors="replace")

    adb("shell", "am", "start", "-n", "com.talo.dev/.MainActivity")
    time.sleep(1)
    xml = ensure_chat()
    if "Send message" not in xml:
        print(f"CASE_FAIL test_id={test_id} reason=not_on_chat", flush=True)
        Path = __import__("pathlib").Path
        Path(f"{out_base}.xml").write_text(xml, encoding="utf-8")
        adb("exec-out", "screencap", "-p")
        # still try screencap to file via shell redirect from caller style
        subprocess.run(
            f"{ADB} exec-out screencap -p > {out_base}.png",
            shell=True,
            check=False,
        )
        return 1

    eb = edit_bounds(xml)
    if eb:
        tap(*center(eb))
        time.sleep(0.45)
    clear_composer()
    time.sleep(0.25)
    type_prompt(prompt)
    # Keyboard open shifts Send — always re-dump before first tap (never reuse pre-type bounds).
    time.sleep(1.2)

    sent = 0
    for _attempt in range(1, 19):
        xml = dump_ui()  # fresh dump after keyboard / prior nudge
        if tap_send(xml):
            time.sleep(0.7)
            after = dump_ui()
            if composer_empty(after):
                sent = 1
                break
            # retry one more tap on fresh coords (still no Enter)
            tap_send(after)
            time.sleep(0.5)
            after = dump_ui()
            if composer_empty(after):
                sent = 1
                break
        else:
            # Nudge RN controlled input so Send enables (DEL only — not ENTER)
            adb("shell", "input", "text", "a")
            adb("shell", "input", "keyevent", "67")
        time.sleep(0.35)

    time.sleep(25)

    subprocess.run(
        f"{ADB} exec-out screencap -p > {out_base}.png",
        shell=True,
        check=False,
    )
    xml = dump_ui()
    with open(f"{out_base}.xml", "w", encoding="utf-8") as f:
        f.write(xml)
    print(f"CASE_OK test_id={test_id} sent={sent}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
