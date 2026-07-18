"""Gmail connector. Reads are safe; create_draft and send_message are writes
that require an explicit preview + approval before execution.
"""
from __future__ import annotations

import base64
from email.message import EmailMessage

from app.integrations.core.base_connector import READ, WRITE, GoogleConnector
from app.integrations.core.permission_policy import IntegrationError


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
        {"name": "read_message", "mode": READ,
         "description": "Read one email's headers and plain-text body.",
         "params": {"message_id": "string"}},
        {"name": "create_draft", "mode": WRITE,
         "description": "Create a Gmail draft (does NOT send). Requires approval.",
         "params": {"to": "string", "subject": "string", "body": "string"},
         # Beyond the readonly scope that makes Gmail count as "connected" —
         # a connection made before compose/send were requested, or with
         # those boxes unchecked at consent, would otherwise only be caught
         # by a raw provider 403 at execute time.
         "scopes": ["https://www.googleapis.com/auth/gmail.compose"]},
        {"name": "send_message", "mode": WRITE,
         "description": "Send an email. Requires explicit approval.",
         "params": {"to": "string", "subject": "string", "body": "string"},
         "scopes": ["https://www.googleapis.com/auth/gmail.send"]},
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
        """Return (items, next_cursor, cursor_kind, done). Recent inbox messages
        with metadata headers (From/To/Cc/Subject/Date) + snippet + labels."""
        svc = self._service()
        resp = svc.users().messages().list(userId="me", maxResults=25).execute()
        items = []
        for ref in resp.get("messages", []):
            msg = (
                svc.users().messages()
                .get(userId="me", id=ref["id"], format="metadata",
                     metadataHeaders=["From", "To", "Cc", "Subject", "Date"])
                .execute()
            )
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

    def _extract_body(self, payload: dict) -> str:
        mime = payload.get("mimeType", "")
        data = payload.get("body", {}).get("data")
        if data and mime.startswith("text/plain"):
            return base64.urlsafe_b64decode(data.encode("ascii")).decode("utf-8", errors="replace")
        for part in payload.get("parts", []) or []:
            text = self._extract_body(part)
            if text:
                return text
        return ""

    def _build_raw(self, to: str, subject: str, body: str) -> str:
        if not to:
            raise IntegrationError("'to' is required.")
        message = EmailMessage()
        message["To"] = to
        message["Subject"] = subject or ""
        message.set_content(body or "")
        return base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")

    # --- read handlers ---
    def read_search_messages(self, params: dict) -> dict:
        return self._list(params.get("query", ""), params.get("max_results", 10))

    def read_list_unread(self, params: dict) -> dict:
        return self._list("is:unread", params.get("max_results", 10))

    def read_read_message(self, params: dict) -> dict:
        message_id = params.get("message_id")
        if not message_id:
            raise IntegrationError("'message_id' is required.")
        svc = self._service()
        msg = svc.users().messages().get(userId="me", id=message_id, format="full").execute()
        summary = self._summarize(msg)
        summary["body"] = self._extract_body(msg.get("payload", {}))
        return summary

    # --- write previews ---
    def preview_create_draft(self, params: dict) -> dict:
        return {
            "summary": "Create a Gmail draft (will not be sent)",
            "to": params.get("to"),
            "subject": params.get("subject"),
            "body": params.get("body"),
        }

    def preview_send_message(self, params: dict) -> dict:
        return {
            "summary": "Send an email",
            "to": params.get("to"),
            "subject": params.get("subject"),
            "body": params.get("body"),
            "warning": "Approving this will send a real email immediately.",
        }

    # --- write executes ---
    def execute_create_draft(self, params: dict) -> dict:
        raw = self._build_raw(params.get("to"), params.get("subject"), params.get("body"))
        draft = self._service().users().drafts().create(
            userId="me", body={"message": {"raw": raw}}
        ).execute()
        return {
            "status": "draft_created",
            "draft_id": draft.get("id"),
            "message_id": draft.get("message", {}).get("id"),
            "_audit": {"status": "draft_created", "to": params.get("to")},
        }

    def execute_send_message(self, params: dict) -> dict:
        raw = self._build_raw(params.get("to"), params.get("subject"), params.get("body"))
        sent = self._service().users().messages().send(
            userId="me", body={"raw": raw}
        ).execute()
        return {
            "status": "sent",
            "message_id": sent.get("id"),
            "_audit": {"status": "sent", "to": params.get("to")},
        }
