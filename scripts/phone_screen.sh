#!/usr/bin/env bash
# Pull a live phone screenshot + chat text from the laptop adb host
# onto the office server for Cursor/chat embedding / copy-paste.
#
# USB + adb live on the laptop — never run adb from this server directly.
#
# Usage:
#   scripts/phone_screen.sh              # one frame → artifacts/phone-screen/
#   scripts/phone_screen.sh --watch 3    # refresh every 3s until Ctrl-C
#   scripts/phone_screen.sh --no-dump    # PNG only (skip XML + chat text)
#
# Env overrides:
#   QA_LAPTOP   (default taj@100.80.67.26)
#   QA_SSH_KEY  (default ~/.ssh/id_ed25519_talo_laptop)
#   QA_DEVICE   (default RZ8N71AN31E)
set -euo pipefail

LAPTOP="${QA_LAPTOP:-taj@100.80.67.26}"
SSH_KEY="${QA_SSH_KEY:-$HOME/.ssh/id_ed25519_talo_laptop}"
DEVICE="${QA_DEVICE:-RZ8N71AN31E}"
# Expanded on the laptop shell (quoted so local bash does not expand it).
ADB='$HOME/Android/Sdk/platform-tools/adb'

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
OUT_DIR="${PHONE_SCREEN_DIR:-$ROOT/artifacts/phone-screen}"

WATCH_SEC=""
DUMP=1

usage() {
  cat <<'EOF'
Usage: phone_screen.sh [--watch N] [--dump|--no-dump] [-h|--help]

  --watch N    Repeat every N seconds (default 3 if flag present with no N)
  --dump       Save uiautomator XML + extract chat text (default)
  --no-dump    PNG only
  -h, --help   Show this help

Writes:
  artifacts/phone-screen/latest.png
  artifacts/phone-screen/latest-chat.txt
  artifacts/phone-screen/latest.xml
  artifacts/phone-screen/phone-YYYYmmdd-HHMMSS.{png,xml,txt}
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --watch)
      if [[ $# -ge 2 && "$2" =~ ^[0-9]+(\.[0-9]+)?$ ]]; then
        WATCH_SEC="$2"
        shift 2
      else
        WATCH_SEC=3
        shift
      fi
      ;;
    --watch=*)
      WATCH_SEC="${1#*=}"
      shift
      ;;
    --dump)
      DUMP=1
      shift
      ;;
    --no-dump)
      DUMP=0
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown arg: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

mkdir -p "$OUT_DIR"

ssh_cmd() {
  ssh -i "$SSH_KEY" \
    -o BatchMode=yes \
    -o StrictHostKeyChecking=accept-new \
    -o ConnectTimeout=15 \
    "$LAPTOP" "$@"
}

extract_chat() {
  local xml_path="$1" chat_path="$2"
  python3 - "$xml_path" "$chat_path" <<'PY'
import re, sys
from html import unescape
from pathlib import Path

xml_path, out_path = Path(sys.argv[1]), Path(sys.argv[2])
xml = xml_path.read_text(encoding="utf-8", errors="replace")

CHROME = {
    "", " ", "Chat", "Ask TALO", "Ask Talo", "Message",
    "Send message", "Back", "Navigate up", "TALO",
}
CHROME_DESC = {
    "Back to home", "Chat history", "Turn on read-aloud",
    "Turn off read-aloud", "Attach file", "Start voice input",
    "Send message", "Add an event",
}

# Screen width from root bounds if present
root = re.search(r'bounds="\[0,0\]\[(\d+),(\d+)\]"', xml)
width = int(root.group(1)) if root else 1080
mid = width // 2

bubbles = []
for tag in re.findall(r"<node\b[^>]*>", xml):
    cls = re.search(r'class="([^"]*)"', tag)
    if not cls or "TextView" not in cls.group(1):
        continue
    tm = re.search(r'\btext="([^"]*)"', tag)
    if not tm:
        continue
    text = unescape(tm.group(1).replace("&#10;", "\n").replace("&#13;", "\r")).strip()
    if not text or text in CHROME:
        continue
    dm = re.search(r'\bcontent-desc="([^"]*)"', tag)
    desc = unescape(dm.group(1)) if dm else ""
    if desc in CHROME_DESC:
        continue
    bm = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', tag)
    if not bm:
        continue
    l, t, r, b = map(int, bm.groups())
    # Composer EditText is not TextView; skip tiny chrome labels near top/bottom bars
    if t < 200 or t > (int(root.group(2)) if root else 2340) - 200:
        continue
    role = "user" if l >= mid else "assistant"
    bubbles.append((t, l, role, text))

bubbles.sort(key=lambda x: (x[0], x[1]))

# Dedupe identical consecutive (role, text) — RN sometimes mirrors nodes
deduped = []
for _t, _l, role, text in bubbles:
    if deduped and deduped[-1][0] == role and deduped[-1][1] == text:
        continue
    deduped.append((role, text))

lines = []
if not deduped:
    lines.append("(no chat bubbles visible in UI dump — scroll the phone or open Chat)")
else:
    for role, text in deduped:
        label = "User" if role == "user" else "TALO"
        lines.append(f"{label}:")
        lines.append(text)
        lines.append("")

out_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
print(f"ok: {out_path} ({len(deduped)} bubbles)")
PY
}

capture_once() {
  local ts stamp tmp_png tmp_xml latest stamped
  ts="$(date +%Y%m%d-%H%M%S)"
  stamp="phone-${ts}"
  tmp_png="$(mktemp "$OUT_DIR/.cap.XXXXXX.png")"
  latest="$OUT_DIR/latest.png"
  stamped="$OUT_DIR/${stamp}.png"

  # Binary PNG over SSH stdout — no TTY allocation.
  # shellcheck disable=SC2029
  if ! ssh_cmd "$ADB -s $DEVICE exec-out screencap -p" >"$tmp_png"; then
    rm -f "$tmp_png"
    echo "error: screencap failed (laptop=$LAPTOP device=$DEVICE)" >&2
    return 1
  fi

  if [[ ! -s "$tmp_png" ]]; then
    rm -f "$tmp_png"
    echo "error: empty PNG from screencap" >&2
    return 1
  fi

  if ! file "$tmp_png" | grep -qi 'PNG image'; then
    echo "error: not a PNG ($(file -b "$tmp_png"); $(wc -c <"$tmp_png") bytes)" >&2
    rm -f "$tmp_png"
    return 1
  fi

  cp -f "$tmp_png" "$stamped"
  mv -f "$tmp_png" "$latest"

  local size
  size="$(wc -c <"$latest" | tr -d ' ')"
  echo "ok: $latest ($size bytes) + $stamped"

  if [[ "$DUMP" -eq 1 ]]; then
    tmp_xml="$(mktemp "$OUT_DIR/.dump.XXXXXX.xml")"
    # shellcheck disable=SC2029
    if ssh_cmd "$ADB -s $DEVICE shell uiautomator dump /sdcard/uidump.xml >/dev/null && $ADB -s $DEVICE exec-out cat /sdcard/uidump.xml" >"$tmp_xml"; then
      cp -f "$tmp_xml" "$OUT_DIR/${stamp}.xml"
      mv -f "$tmp_xml" "$OUT_DIR/latest.xml"
      echo "ok: $OUT_DIR/latest.xml + $OUT_DIR/${stamp}.xml"
      extract_chat "$OUT_DIR/latest.xml" "$OUT_DIR/latest-chat.txt"
      cp -f "$OUT_DIR/latest-chat.txt" "$OUT_DIR/${stamp}-chat.txt"
    else
      rm -f "$tmp_xml"
      echo "warn: uiautomator dump failed" >&2
    fi
  fi
}

if [[ -n "$WATCH_SEC" ]]; then
  echo "watching every ${WATCH_SEC}s → $OUT_DIR/latest.png (Ctrl-C to stop)"
  while true; do
    capture_once || true
    sleep "$WATCH_SEC"
  done
else
  capture_once
fi
