#!/usr/bin/env bash
# Run one chat prompt on the phone (adb). Args: TEST_ID PROMPT_B64 OUT_BASE
# OUT_BASE is remote path prefix without extension (.png / .xml written).
set -euo pipefail
export PATH="$PATH:${HOME}/.maestro/bin:${HOME}/Android/Sdk/platform-tools"
ADB="${HOME}/Android/Sdk/platform-tools/adb"
TEST_ID="${1:?}"
PROMPT_B64="${2:?}"
OUT_BASE="${3:?}"
PROMPT=$(printf '%s' "$PROMPT_B64" | base64 -d)

$ADB shell am start -n com.talo.dev/.MainActivity >/dev/null 2>&1 || true
sleep 1

ensure_chat() {
  $ADB shell uiautomator dump /sdcard/uidump.xml >/dev/null 2>&1 || true
  if $ADB shell cat /sdcard/uidump.xml 2>/dev/null | grep -q 'content-desc="Send message"'; then
    return 0
  fi
  if $ADB shell cat /sdcard/uidump.xml 2>/dev/null | grep -q 'content-desc="Add an event"'; then
    $ADB shell input tap 247 1182
    sleep 2
    return 0
  fi
  $ADB shell input tap 150 2216
  sleep 1
  $ADB shell uiautomator dump /sdcard/uidump.xml >/dev/null 2>&1 || true
  if $ADB shell cat /sdcard/uidump.xml 2>/dev/null | grep -q 'content-desc="Add an event"'; then
    $ADB shell input tap 247 1182
    sleep 2
  fi
}

ensure_chat
$ADB shell uiautomator dump /sdcard/uidump.xml >/dev/null 2>&1 || true
DUMP=$($ADB shell cat /sdcard/uidump.xml 2>/dev/null || true)

TX=472
TY=2179
# Parse first EditText bounds [L,T][R,B]
B=$(printf '%s' "$DUMP" | grep -o 'class="android.widget.EditText"[^>]*' | head -1 | grep -o 'bounds="\[[0-9,]*\]\[[0-9,]*\]"' | head -1 | sed 's/bounds="//;s/"$//' || true)
if [ -n "${B:-}" ]; then
  L=$(echo "$B" | sed 's/^\[//;s/\].*//' | cut -d, -f1)
  T=$(echo "$B" | sed 's/^\[//;s/\].*//' | cut -d, -f2)
  R=$(echo "$B" | sed 's/.*\]\[//;s/\]$//' | cut -d, -f1)
  Btm=$(echo "$B" | sed 's/.*\]\[//;s/\]$//' | cut -d, -f2)
  TX=$(( (L + R) / 2 ))
  TY=$(( (T + Btm) / 2 ))
fi

$ADB shell input tap "$TX" "$TY"
sleep 0.4
$ADB shell input keyevent KEYCODE_MOVE_END || true
$ADB shell 'for i in $(seq 1 80); do input keyevent 67; done'

SAFE=$(printf '%s' "$PROMPT" | tr -cd "A-Za-z0-9 .,?!@:/_'-" | sed 's/ /%s/g')
$ADB shell input text "$SAFE" || true
sleep 0.5

# Send button
SX=956
SY=2188
SB=$(printf '%s' "$DUMP" | grep -o 'content-desc="Send message"[^>]*' | head -1 | grep -o 'bounds="\[[0-9,]*\]\[[0-9,]*\]"' | head -1 | sed 's/bounds="//;s/"$//' || true)
if [ -z "${SB:-}" ]; then
  $ADB shell uiautomator dump /sdcard/uidump.xml >/dev/null 2>&1 || true
  DUMP2=$($ADB shell cat /sdcard/uidump.xml 2>/dev/null || true)
  SB=$(printf '%s' "$DUMP2" | grep -o 'content-desc="Send message"[^>]*' | head -1 | grep -o 'bounds="\[[0-9,]*\]\[[0-9,]*\]"' | head -1 | sed 's/bounds="//;s/"$//' || true)
fi
if [ -n "${SB:-}" ]; then
  L=$(echo "$SB" | sed 's/^\[//;s/\].*//' | cut -d, -f1)
  T=$(echo "$SB" | sed 's/^\[//;s/\].*//' | cut -d, -f2)
  R=$(echo "$SB" | sed 's/.*\]\[//;s/\]$//' | cut -d, -f1)
  Btm=$(echo "$SB" | sed 's/.*\]\[//;s/\]$//' | cut -d, -f2)
  SX=$(( (L + R) / 2 ))
  SY=$(( (T + Btm) / 2 ))
fi
$ADB shell input tap "$SX" "$SY"

# Wait for assistant (LLM)
sleep 25

$ADB exec-out screencap -p > "${OUT_BASE}.png"
$ADB shell uiautomator dump /sdcard/uidump.xml >/dev/null 2>&1 || true
$ADB shell cat /sdcard/uidump.xml > "${OUT_BASE}.xml"
echo "CASE_OK test_id=${TEST_ID}"
