"""Unit checks for QA phone orchestrator leaked-kind classifier (no device)."""
from __future__ import annotations

import importlib.util
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts" / "qa_phone_orchestrator.py"
# When tests run with only `backend/` mounted at /app, fall back to sibling path.
if not _SCRIPTS.is_file():
    _SCRIPTS = Path("/work/scripts/qa_phone_orchestrator.py")
if not _SCRIPTS.is_file():
    _SCRIPTS = Path(__file__).resolve().parents[1].parent / "scripts" / "qa_phone_orchestrator.py"


def _load():
    spec = importlib.util.spec_from_file_location("qa_phone_orchestrator", _SCRIPTS)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_leaked_kind_detects_attendee_confirm_line():
    qa = _load()
    assert qa._ui_has_leaked_machine_kind("attendee_confirm") == "attendee_confirm"
    assert qa._ui_has_leaked_machine_kind("Hello\nattendee_confirm\n") == "attendee_confirm"


def test_leaked_kind_detects_gmail_and_contacts():
    qa = _load()
    assert qa._ui_has_leaked_machine_kind("gmail_read_only") == "gmail_read_only"
    assert qa._ui_has_leaked_machine_kind("contacts_search") == "contacts_search"
    assert qa._ui_has_leaked_machine_kind("executed") == "executed"


def test_leaked_kind_ignores_human_sentences():
    qa = _load()
    assert qa._ui_has_leaked_machine_kind(
        "Gmail is connected read-only here — I can't send."
    ) is None
    assert qa._ui_has_leaked_machine_kind(
        "Did you mean Jagan (jagan@example.com)?"
    ) is None
    assert qa._ui_has_leaked_machine_kind("You have 2 emails:\nInvoice\nReceipt") is None


def test_classify_fails_on_leaked_kind():
    qa = _load()
    code, passed, _ = qa.classify("attendee_confirm", "should confirm attendee", None)
    assert code == "LEAKED_KIND"
    assert passed is False


def test_smoke_ids_include_p0_humanization_cases():
    qa = _load()
    for tid in ("GML-013", "CAL-002", "CON-001", "MET-001", "GML-001"):
        assert tid in qa.SMOKE_IDS
