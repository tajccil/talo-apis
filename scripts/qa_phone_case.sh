#!/usr/bin/env bash
# Thin wrapper: orchestrator still scp+invokes qa_phone_case.sh.
# Real driver is qa_phone_case.py (robust Send bounds on single-line UI dumps).
set -euo pipefail
export PATH="$PATH:${HOME}/.maestro/bin:${HOME}/Android/Sdk/platform-tools"
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# When scp'd to /tmp on the laptop, python sibling may be /tmp/qa_phone_case.py
PY="$DIR/qa_phone_case.py"
if [ ! -f "$PY" ]; then
  PY="/tmp/qa_phone_case.py"
fi
exec python3 "$PY" "$@"
