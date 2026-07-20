"""Shared confirmation / pending-workflow state helpers.

The single, provider-agnostic home for deciding when a user's reply ABORTS an
in-progress workflow — one that is waiting on a follow-up question ("what time?",
"anyone else?") or a confirmation ("schedule it anyway?", "which provider?") —
rather than answering it.

Kept deliberately free of any calendar/email/task specifics so every flow
cancels on exactly the same phrases: the collect pipeline calls
``is_cancellation`` once, centrally, before it ever tries to route the reply to a
tool. That is what stops a mid-workflow "cancel it" from being (mis)read as a
brand-new "cancel <an event>" delete request.
"""
from __future__ import annotations

import re

# Explicit abort phrases. Deliberately NARROWER than a plain decline: a bare
# "no"/"nope"/"that's all" ANSWERS an optional follow-up round ("anyone else? ->
# no" books the meeting), it must never tear the workflow down. Only an
# unambiguous "stop what we're doing" phrase counts as a cancellation here.
_CANCEL_RE = re.compile(
    r"^\s*(?:"
    r"cancel(?:\s+(?:it|that|this|please))?|"
    r"never\s?mind|nvm|"
    r"forget\s+(?:it|that|this)|"
    r"stop(?:\s+it|\s+that)?|"
    r"abort(?:\s+(?:it|that))?|"
    r"drop\s+(?:it|that|this)|"
    r"scrap\s+(?:it|that|this)|"
    r"leave\s+it|"
    r"don'?t\s+bother|do\s+not\s+bother|"
    r"nvm\s+it"
    r")\s*[.!,]*\s*$",
    re.I,
)


def is_cancellation(message: str) -> bool:
    """True when ``message`` explicitly asks to abort the current workflow.

    Matches "cancel" / "cancel it" / "never mind" / "nvm" / "stop" / "forget it"
    / "leave it" / "abort" / "drop it" / "don't bother" and close variants.

    Intentionally does NOT match a plain decline ("no", "nope", "none", "that's
    all") — those close an optional follow-up round and let the workflow COMPLETE,
    so "anyone else? -> no" still books the meeting rather than cancelling it.
    Nor does it match a fresh command that merely contains a verb, e.g. "cancel
    the 3pm meeting" (that is a real delete request, not an abort), because the
    anchored pattern requires the whole message to be the abort phrase.
    """
    return bool(_CANCEL_RE.match(message or ""))
