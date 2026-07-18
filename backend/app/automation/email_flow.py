"""Deep, read-only understanding of a Gmail search result, and the
conversation memory that lets a follow-up ("open the latest one", "what are
the notes?", "summarise the attachment") resolve without re-asking which
email is meant.

Two responsibilities, mirroring existing narrow helper modules
(``calendar_flow.py`` for state-carrying, ``knowledge_reply.py`` for
LLM-synthesised answers) rather than growing ``collect_service.py`` further:

1. **Deep read** (:func:`answer_with_content`): once a search finds a message,
   fetch its full body + attachment CONTENT (not just metadata) and answer the
   user's actual question with one Gemini call, instead of a raw list of
   subject lines. Attachments are only ever downloaded/read here, on demand
   for a specific message actually being discussed -- never pre-fetched in
   bulk (see gmail_connector.py's ``get_attachment``).
2. **Conversation memory** (:func:`resolve_referenced_email` and friends): the
   compact ``{message_id, subject, from, date}`` shape of whatever was just
   shown rides along in the client-carried ``state`` dict (the same mechanism
   ``calendar_context`` already uses), so "the latest one" / "that email"
   resolve from it instead of the (read-only) Gmail API being re-queried
   speculatively on every turn.
"""
from __future__ import annotations

import logging
import os

import requests

log = logging.getLogger(__name__)

_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

# Capped low: reading N attachments means N extra Gemini calls plus N Gmail
# attachment downloads for a single turn -- "only read attachments when
# needed" (see the module docstring's performance note) means bounding this,
# not "read everything the email has".
_MAX_ATTACHMENTS_READ = 3

_SYSTEM = (
    "You are a read-only email assistant. You are given one or more emails "
    "(subject, sender, date, body, and any attachment content already "
    "extracted for you) plus the user's question. Answer exactly what they "
    "asked, using the body and attachment content together -- don't just "
    "repeat the subject line back at them. Be concise and specific; quote "
    "relevant details (dates, amounts, names, action items) rather than being "
    "vague. Never suggest sending, replying to, forwarding, or deleting an "
    "email, or adding a contact -- you are strictly read-only and the user "
    "hasn't asked for any of that. Plain conversational prose, no "
    "markdown/JSON/headings."
)

# Hint words for "the email/attachment we were just discussing" style
# follow-ups, and for detecting a fresh message that wants CONTENT (not just a
# list of subjects) in the first place.
_REFERENCE_HINTS = (
    "that email", "that message", "the email", "the message", "this email",
    "the latest one", "the newest one", "the first one", "open it", "open that",
    "the notes", "the attachment", "the pdf", "the document", "the file",
)
_DEEP_READ_CUES = (
    "check", "read", "summar", "what does it say", "what's in", "whats in",
    "tell me about", "notes", "what did", "open", "details", "content",
)


def wants_deep_read(message: str) -> bool:
    """True when the user wants the actual CONTENT of an email (read/check/
    summarise/what does it say/notes), not just a list of subject lines."""
    low = (message or "").lower()
    return any(cue in low for cue in _DEEP_READ_CUES)


def email_context_results(messages: list[dict]) -> list[dict]:
    """The compact, state-carryable shape for a batch of search-result
    messages -- just enough to resolve a later "open the latest one" without
    re-fetching from Gmail. Newest-first, matching the order search/read
    results already arrive in."""
    return [
        {
            "message_id": m.get("id"),
            "thread_id": m.get("thread_id"),
            "subject": m.get("subject"),
            "from": m.get("from"),
            "date": m.get("date"),
        }
        for m in (messages or []) if m.get("id")
    ]


def resolve_referenced_email(message: str, email_context: dict | None) -> dict | None:
    """The specific prior result a follow-up like "open the latest one" /
    "summarise the attachment" refers to, or None when there's no active email
    context or the message doesn't look like a reference to one.

    ``email_context`` is ``{"results": [...]}`` as stored server-side on the
    ``Conversation`` document (see collect_service._recall_email_context) --
    not the client-carried ``state`` dict, since a synthesised email answer is
    a terminal ``matched: false`` reply the frontend never round-trips
    ``state`` forward from.
    """
    results = (email_context or {}).get("results") or []
    if not results:
        return None
    low = (message or "").lower()
    if not any(hint in low for hint in _REFERENCE_HINTS) and not wants_deep_read(message):
        return None
    return results[0]


def _connector(user):
    from app.integrations.google.gmail_connector import GmailConnector
    return GmailConnector(user)


def search(user, query: str, max_results: int = 10) -> dict | None:
    """Run a live Gmail search now (not deferred to the client's normal
    /execute round trip) -- so a deep-read turn can search and synthesise an
    answer in one step. None on any failure (not connected, network, etc.) --
    the caller falls back to the normal list-view flow."""
    try:
        return _connector(user).execute_read_action(
            "search_messages", {"query": query, "max_results": max_results},
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("email_flow: search failed: %s", exc)
        return None


def _read_attachment_texts(user, message_id: str, attachments: list[dict], config) -> list[str]:
    """Best-effort content summary for up to _MAX_ATTACHMENTS_READ attachments
    -- a failure reading any single one is skipped, never aborts the others."""
    from app.automation import vision

    summaries: list[str] = []
    conn = _connector(user)
    for att in (attachments or [])[:_MAX_ATTACHMENTS_READ]:
        attachment_id = att.get("attachment_id")
        if not attachment_id:
            continue
        downloaded = None
        try:
            downloaded = conn.execute_read_action("get_attachment", {
                "message_id": message_id,
                "attachment_id": attachment_id,
                "filename": att.get("filename"),
                "mime_type": att.get("mime_type"),
            })
            text = vision.read_attachment(
                config, downloaded["file_path"], downloaded["content_type"],
                "Extract and summarise the full content of this file.",
            )
            if text:
                summaries.append(f"Attachment \"{att.get('filename') or 'file'}\":\n{text}")
        except Exception as exc:  # noqa: BLE001 — one bad attachment must not sink the others
            log.warning("email_flow: failed to read attachment %s: %s", attachment_id, exc)
        finally:
            if downloaded and downloaded.get("file_path"):
                try:
                    os.remove(downloaded["file_path"])
                except OSError:
                    pass
    return summaries


def answer_with_content(config, user, question: str, message_id: str) -> str | None:
    """Read one message's full body + attachment content and answer
    ``question`` about it with a single Gemini call. None on any failure (no
    key, message unreadable, network) -- the caller falls back to the plain
    subject-line list a search already produces."""
    if not (config.get("LLM_ASSIST_ENABLED") and config.get("GEMINI_API_KEY")):
        return None
    try:
        full = _connector(user).execute_read_action("read_message", {"message_id": message_id})
    except Exception as exc:  # noqa: BLE001
        log.warning("email_flow: failed to read message %s: %s", message_id, exc)
        return None

    attachment_texts = _read_attachment_texts(user, message_id, full.get("attachments"), config)
    context_lines = [
        f"From: {full.get('from') or 'unknown'}",
        f"Date: {full.get('date') or 'unknown'}",
        f"Subject: {full.get('subject') or '(no subject)'}",
        "",
        full.get("body") or "(no body text)",
    ]
    if attachment_texts:
        context_lines.append("")
        context_lines.extend(attachment_texts)

    api_key = config.get("GEMINI_API_KEY")
    model = config.get("GEMINI_MODEL") or "gemini-2.5-pro"
    timeout = config.get("LLM_TIMEOUT_SECONDS") or 20
    body = {
        "systemInstruction": {"parts": [{"text": _SYSTEM}]},
        "contents": [{
            "role": "user",
            "parts": [
                {"text": "\n".join(context_lines)},
                {"text": f"The user's question: {question}"},
            ],
        }],
        "generationConfig": {"temperature": 0.2},
    }
    try:
        resp = requests.post(_ENDPOINT.format(model=model), params={"key": api_key}, json=body, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 — best-effort; never break the chat turn
        log.warning("email_flow: synthesis request failed: %s", exc)
        return None
    if resp.status_code != 200:
        log.warning("email_flow: synthesis Gemini HTTP %s: %s", resp.status_code, resp.text[:400])
        return None
    try:
        text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
    except Exception as exc:  # noqa: BLE001
        log.warning("email_flow: synthesis returned unparseable output: %s", exc)
        return None
    return (text or "").strip() or None


def no_match_message(hint: str, candidate_names: list[str] | None = None) -> str:
    """The spec's requested phrasing for a failed sender search -- explains
    WHAT was searched instead of a bare "I couldn't find X"."""
    if candidate_names:
        names = "; ".join(candidate_names)
        return (
            f'I found matching senders for "{hint}" ({names}), but none of them '
            "have any recent emails."
        )
    return (
        f'No emails matched "{hint}". I searched display names, aliases, and '
        "email addresses."
    )


def trim_for_listing(messages: list[dict]) -> list[dict]:
    """``{"from","subject"}`` only -- the "what are my mails" broad-listing
    shape (US: strict from/subject, no id/thread/snippet/date/HTML/body).
    Other Gmail/Outlook Mail intents keep their richer connector shape
    unchanged; this is only applied to the specific broad-listing turn (see
    ``gmail_query.is_broad_mail_listing`` / ``api/automation.py``'s
    ``execute()``)."""
    return [{"from": m.get("from"), "subject": m.get("subject")} for m in (messages or [])]
