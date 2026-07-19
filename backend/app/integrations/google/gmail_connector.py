"""Gmail connector. Strictly read-only -- no send/draft/reply/forward/delete/
archive/spam/label/contact-creation capability exists here by design (see
US "intelligent read-only email assistant"). Outlook Mail's independent
send/draft capability is untouched; only Gmail's concrete capability is gone.
"""
from __future__ import annotations

import base64
import os
import tempfile

from app.integrations.core.base_connector import READ, GoogleConnector
from app.integrations.core.permission_policy import IntegrationError
from app.integrations.google.sync_normalizers import message_body_and_attachments


class GmailConnector(GoogleConnector):
    key = "gmail"
    label = "Gmail"
    service_key = "gmail"
    google_api = "gmail"
    google_api_version = "v1"

    CAPABILITIES = [
        {"name": "search_messages", "mode": READ,
         "description": "Search emails using a Gmail query string.",
         "params": {"query": "string (Gmail search syntax)", "max_results": "int <= 25"}},
        {"name": "list_unread", "mode": READ,
         "description": "List unread emails.",
         "params": {"max_results": "int <= 25"}},
        {"name": "count_messages", "mode": READ,
         "description": "Count emails matching a Gmail search query (e.g. is:unread, in:inbox) "
                         "WITHOUT listing them -- for \"how many\"/\"count\" questions. Accurate "
                         "regardless of any listing max_results cap.",
         "params": {"query": "string (Gmail search syntax; defaults to in:inbox)"}},
        {"name": "list_drafts", "mode": READ,
         "description": "List Gmail drafts (does not create or send one).",
         "params": {"max_results": "int <= 25"}},
        {"name": "read_message", "mode": READ,
         "description": "Read one email's headers, plain-text/HTML body, and attachment metadata.",
         "params": {"message_id": "string"}},
        {"name": "read_thread", "mode": READ,
         "description": "Read an entire Gmail thread -- every message, including replies and quoted content.",
         "params": {"thread_id": "string"}},
        {"name": "get_attachment", "mode": READ,
         "description": "Download one attachment's bytes to a temp file so its content can be read.",
         "params": {"message_id": "string", "attachment_id": "string",
                    "filename": "string (optional)", "mime_type": "string (optional)"}},
    ]

    # Background knowledge sync (custom snapshot fetch — Gmail has no delta feed
    # wired here; dedup via KnowledgeItem.content_hash makes each tick idempotent).
    SYNC_SOURCES = [
        {
            "resource": "messages",
            "item_type": "email",
            "cursor_type": "custom",
            "normalize": "sync_normalize_message",
            "requires_scope": ["gmail.readonly"],
        },
    ]

    def sync_normalize_message(self, raw: dict) -> dict | None:
        from app.integrations.google import sync_normalizers
        return sync_normalizers.normalize_message(raw)

    def sync_fetch_page(self, cfg: dict, cursor):
        """Return (items, next_cursor, cursor_kind, done). Recent inbox messages,
        full body included (not just metadata/snippet) so the knowledge base can
        embed/search the actual content, not only the subject line -- see
        sync_normalizers.normalize_message. Same one-HTTP-call-per-message cost
        as a metadata-only fetch, just a larger response payload."""
        svc = self._service()
        resp = svc.users().messages().list(userId="me", maxResults=25).execute()
        items = []
        for ref in resp.get("messages", []):
            msg = svc.users().messages().get(userId="me", id=ref["id"], format="full").execute()
            items.append(msg)
        return items, None, "timestamp", True

    # --- helpers ---
    def _summarize(self, msg: dict) -> dict:
        headers = {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}
        return {
            "id": msg.get("id"),
            "thread_id": msg.get("threadId"),
            "snippet": msg.get("snippet"),
            "from": headers.get("from"),
            "to": headers.get("to"),
            "subject": headers.get("subject"),
            "date": headers.get("date"),
        }

    def _list(self, query: str, max_results) -> dict:
        max_results = min(int(max_results or 10), 25)
        svc = self._service()
        resp = svc.users().messages().list(userId="me", q=query, maxResults=max_results).execute()
        items = []
        for ref in resp.get("messages", []):
            msg = (
                svc.users().messages()
                .get(userId="me", id=ref["id"], format="metadata",
                     metadataHeaders=["From", "To", "Subject", "Date"])
                .execute()
            )
            items.append(self._summarize(msg))
        return {"query": query, "messages": items, "count": len(items)}

    # Body/attachment extraction (``_walk_payload``/HTML-fallback logic) lives
    # in sync_normalizers.py and is shared with the background sync path
    # (normalize_message) via ``message_body_and_attachments`` -- one
    # implementation, not two.

    # --- read handlers ---
    def read_search_messages(self, params: dict) -> dict:
        return self._list(params.get("query", ""), params.get("max_results", 10))

    def read_list_unread(self, params: dict) -> dict:
        return self._list("is:unread", params.get("max_results", 10))

    def read_count_messages(self, params: dict) -> dict:
        """The TRUE count of messages matching ``query`` -- read straight off
        the API's own ``resultSizeEstimate``, never ``len()`` of a listing
        page. A listing call (``_list``/``read_list_unread``) caps at
        ``max_results`` (10 by default, 25 at most), so counting "how many"
        by the length of that page silently truncates to whatever the cap
        happened to be -- e.g. reporting "10 unread" when the mailbox
        actually has 15. ``resultSizeEstimate`` reflects the WHOLE match set
        regardless of ``maxResults``/pagination (Gmail API reference,
        ``users.messages.list``), so ``maxResults=1`` here is just keeping
        the single HTTP call cheap -- we never need the messages themselves.

        Spam and Trash are excluded by default (Gmail only includes them when
        ``includeSpamTrash`` is set, which this deliberately never sets) --
        that matches Gmail's own displayed unread/mailbox count, not an
        omission to fix. Drafts and Sent are naturally excluded too: a Sent
        message is never unread, and Drafts aren't real messages `is:unread`
        (or a bare `in:inbox`) would ever match.
        """
        query = (params.get("query") or "in:inbox").strip() or "in:inbox"
        svc = self._service()
        resp = svc.users().messages().list(userId="me", q=query, maxResults=1).execute()
        return {"query": query, "count": resp.get("resultSizeEstimate", 0)}

    def read_list_drafts(self, params: dict) -> dict:
        # Gmail's own "in:drafts" search operator, same as typing it into the
        # Gmail search bar -- no separate drafts() resource needed for listing.
        return self._list("in:drafts", params.get("max_results", 10))

    def read_read_message(self, params: dict) -> dict:
        message_id = params.get("message_id")
        if not message_id:
            raise IntegrationError("'message_id' is required.")
        svc = self._service()
        msg = svc.users().messages().get(userId="me", id=message_id, format="full").execute()
        summary = self._summarize(msg)
        body_text, body_html, attachments = message_body_and_attachments(msg.get("payload", {}))
        summary["body"] = body_text
        summary["body_html"] = body_html
        summary["attachments"] = attachments
        return summary

    def read_read_thread(self, params: dict) -> dict:
        """The whole conversation -- every message in the thread, each with
        its own body/attachments, so a reply/quoted-message chain reads as a
        single answer instead of only the newest message."""
        thread_id = params.get("thread_id")
        if not thread_id:
            raise IntegrationError("'thread_id' is required.")
        svc = self._service()
        thread = svc.users().threads().get(userId="me", id=thread_id, format="full").execute()
        messages = []
        for msg in thread.get("messages", []):
            summary = self._summarize(msg)
            body_text, body_html, attachments = message_body_and_attachments(msg.get("payload", {}))
            summary["body"] = body_text
            summary["body_html"] = body_html
            summary["attachments"] = attachments
            messages.append(summary)
        return {"thread_id": thread_id, "messages": messages, "count": len(messages)}

    def read_get_attachment(self, params: dict) -> dict:
        """Download one attachment's bytes to a temp file and return where it
        landed, so the caller can hand the path to the attachment-reading
        pipeline (PDF/DOCX/TXT/CSV/Markdown/image) -- fetched only when a
        specific attachment is actually needed, never pre-downloaded in bulk."""
        message_id = params.get("message_id")
        attachment_id = params.get("attachment_id")
        if not message_id or not attachment_id:
            raise IntegrationError("'message_id' and 'attachment_id' are required.")
        svc = self._service()
        att = svc.users().messages().attachments().get(
            userId="me", messageId=message_id, id=attachment_id
        ).execute()
        data = att.get("data")
        if not data:
            raise IntegrationError("Attachment data unavailable.")
        padded = data + "=" * (-len(data) % 4)
        raw_bytes = base64.urlsafe_b64decode(padded)
        filename = params.get("filename") or "attachment"
        suffix = os.path.splitext(filename)[1]
        fd, path = tempfile.mkstemp(suffix=suffix, prefix="gmail_att_")
        with os.fdopen(fd, "wb") as f:
            f.write(raw_bytes)
        return {
            "file_path": path,
            "filename": filename,
            "content_type": params.get("mime_type") or "application/octet-stream",
            "size": len(raw_bytes),
        }
