#!/usr/bin/env python3
"""Open chat history and start a new chat if the UI allows."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time

ADB = [os.path.expanduser("~/Android/Sdk/platform-tools/adb"), "-s", "RZ8N71AN31E"]


def dump() -> str:
    subprocess.run(ADB + ["shell", "uiautomator", "dump", "/sdcard/uidump.xml"], capture_output=True)
    return subprocess.check_output(ADB + ["exec-out", "cat", "/sdcard/uidump.xml"], text=True)


def center(bounds: tuple[int, int, int, int]) -> tuple[int, int]:
    l, t, r, b = bounds
    return (l + r) // 2, (t + b) // 2


def bounds_for(xml: str, *, desc: str | None = None, text: str | None = None):
    for tag in re.findall(r"<node\b[^>]*>", xml):
        if desc and f'content-desc="{desc}"' not in tag:
            continue
        if text and f'text="{text}"' not in tag:
            continue
        if not desc and not text:
            continue
        bm = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', tag)
        if bm:
            return tuple(map(int, bm.groups()))
    return None


def tap_bounds(b) -> None:
    x, y = center(b)
    subprocess.run(ADB + ["shell", "input", "tap", str(x), str(y)], check=False)
    print(f"tap {x},{y}", flush=True)


def main() -> int:
    xml = dump()
    b = bounds_for(xml, desc="Chat history")
    if not b:
        print("FAIL: no Chat history", flush=True)
        return 1
    tap_bounds(b)
    time.sleep(1.8)
    xml = dump()
    open("/tmp/history_ui.xml", "w").write(xml)
    for tag in re.findall(r"<node\b[^>]*>", xml):
        tm = re.search(r'\btext="([^"]*)"', tag)
        dm = re.search(r'content-desc="([^"]*)"', tag)
        if tm and tm.group(1).strip():
            print("T:", tm.group(1)[:140], flush=True)
        if dm and dm.group(1).strip():
            print("D:", dm.group(1)[:140], flush=True)

    for label in (
        "New chat",
        "New Chat",
        "Start new chat",
        "New conversation",
        "Start chatting",
    ):
        b = bounds_for(xml, text=label) or bounds_for(xml, desc=label)
        if b:
            tap_bounds(b)
            time.sleep(1.5)
            print(f"OK started via {label}", flush=True)
            return 0

    # fallback: look for + FAB
    for tag in re.findall(r"<node\b[^>]*>", xml):
        dm = re.search(r'content-desc="([^"]*)"', tag)
        if not dm:
            continue
        desc = dm.group(1).lower()
        if "new" in desc or desc in ("+", "add"):
            bm = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', tag)
            if bm:
                tap_bounds(tuple(map(int, bm.groups())))
                time.sleep(1.5)
                print(f"OK started via desc={dm.group(1)}", flush=True)
                return 0

    print("WARN: no new-chat control found", flush=True)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
