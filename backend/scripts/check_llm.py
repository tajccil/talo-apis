"""Quick check that the Gemini LLM-assist is configured and reachable.

Run from the backend/ directory after putting GEMINI_API_KEY in backend/.env:

    ../venv/bin/python scripts/check_llm.py
    ../venv/bin/python scripts/check_llm.py "remind me to call mom tomorrow at 6pm"

Prints the tool + parameters the model extracted, or the exact Gemini HTTP
error (e.g. a wrong model name) so you can fix GEMINI_MODEL in backend/.env.
"""
import logging
import os
import sys

# Make the backend package importable whether run from backend/ or scripts/.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Surface the extractor's warnings (HTTP errors, bad model name, etc.) only.
logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

from app.config import Config  # noqa: E402
from app.automation import llm_extractor, tool_registry  # noqa: E402

config = vars(Config)  # dict-like .get() over the config class attributes

instruction = sys.argv[1] if len(sys.argv) > 1 else (
    "create a birthday event for John tomorrow"
)

print(f"GEMINI_MODEL   : {Config.GEMINI_MODEL}")
print(f"key configured : {bool(Config.GEMINI_API_KEY)}")
print(f"assist enabled : {llm_extractor.is_enabled(config)}")
print(f"instruction    : {instruction}\n")

if not llm_extractor.is_enabled(config):
    print("LLM assist is OFF — set GEMINI_API_KEY in backend/.env and retry.")
    raise SystemExit(1)

result = llm_extractor.route(config, instruction, tool_registry.catalog())
if result is None:
    print("\n=> Gemini call failed (see the WARNING above for the reason).")
    print("   Common fix: set GEMINI_MODEL to a model your key supports.")
    raise SystemExit(2)

import json  # noqa: E402

print("=> Extracted:")
print(json.dumps(result, indent=2, ensure_ascii=False))
