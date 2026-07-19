"""Outlook Mail connector: search/read (Mail.Read) and send (Mail.Send).

Mirrors ``GmailConnector``'s action names -- ``search_messages``,
``list_unread``, ``read_message``, ``send_message`` -- so the automation layer's
provider swap can map a Gmail tool to its Outlook twin one-for-one.
"""
from __future__ import annotations

from app.integrations.core import permission_policy as pp
from app.integrations.core.base_connector import READ, WRITE
from app.integrations.microsoft import mail_connector as graph
from app.integrations.microsoft import sync_normalizers
from app.integrations.microsoft.outlook_calendar_connector import MicrosoftConnector


class OutlookMailConnector(MicrosoftConnector):
    key = "outlook_mail"
    label = "Outlook Mail"
    service_key = "outlook_mail"

    # Background knowledge sync (see app/integrations/sync). Inbox messages via
    # Graph delta; bodyPreview (not the full body) keeps the stored volume down.
    SYNC_SOURCES = [
        {
            "resource": "messages",
            "item_type": "email",
            "cursor_type": "delta",
            "initial_path": "/me/mailFolders/inbox/messages/delta",
            "select": [
                "id", "subject", "from", "toRecipients", "ccRecipients",
                "receivedDateTime", "isRead", "importance", "conversationId", "bodyPreview",
            ],
            "normalize": "sync_normalize_message",
            "requires_scope": ["Mail.Read"],
        },
    ]

    def sync_normalize_message(self, raw: dict) -> dict | None:
        return sync_normalizers.normalize_message(raw)

    CAPABILITIES = [
        {"name": "search_messages", "mode": READ,
         "description": "Search Outlook mail for a term.",
         "params": {"query": "string", "max_results": "int <= 25"}},
        {"name": "list_unread", "mode": READ,
         "description": "List unread Outlook emails.",
         "params": {"max_results": "int <= 25"}},
        {"name": "count_messages", "mode": READ,
         "description": "Count Outlook emails (all, or unread only) WITHOUT listing them -- "
                         "for \"how many\"/\"count\" questions. Accurate regardless of any "
                         "listing max_results cap.",
         "params": {"query": "string (Gmail-style syntax from the shared router; only the "
                              "presence of 'is:unread' is honoured -- everything else counts "
                              "all mail, since Outlook has no equivalent free-text query count)"}},
        {"name": "read_message", "mode": READ,
         "description": "Read one Outlook email's headers and body.",
         "params": {"message_id": "string"}},
        {"name": "send_message", "mode": WRITE,
         "description": "Send an Outlook email. Requires explicit approval.",
         "params": {"to": "string", "subject": "string", "body": "string"}},
    ]

    def _account_or_raise(self):
        return pp.require_connected_service(self.user, self.service_key)

    # --- read handlers ---
    def read_search_messages(self, params: dict) -> dict:
        account = self._account_or_raise()
        messages = graph.list_messages(
            account, search=params.get("query"), max_results=params.get("max_results", 10)
        )
        return {"messages": messages, "count": len(messages)}

    def read_list_unread(self, params: dict) -> dict:
        account = self._account_or_raise()
        messages = graph.list_messages(
            account, unread_only=True, max_results=params.get("max_results", 10)
        )
        return {"messages": messages, "count": len(messages)}

    def read_count_messages(self, params: dict) -> dict:
        """See CAPABILITIES description: the shared router only ever compiles
        a Gmail-syntax query string (this is a provider twin of
        ``gmail_count_messages``), and Outlook has no equivalent free-text
        query-count endpoint -- so only the one filter Outlook itself
        natively supports (unread) is honoured; anything else counts the
        whole mailbox, same as a bare `in:inbox` does for Gmail.
        """
        account = self._account_or_raise()
        query = (params.get("query") or "").strip()
        unread_only = "is:unread" in query
        count = graph.count_messages(account, unread_only=unread_only)
        return {"query": query or "in:inbox", "count": count}

    def read_read_message(self, params: dict) -> dict:
        account = self._account_or_raise()
        return graph.read_message(account, params.get("message_id"))

    # --- write preview + execute ---
    def preview_send_message(self, params: dict) -> dict:
        return {
            "summary": "Send an Outlook email",
            "to": params.get("to"),
            "subject": params.get("subject"),
            "body": params.get("body"),
            "warning": "Approving this will send a real email immediately.",
        }

    def execute_send_message(self, params: dict) -> dict:
        account = self._account_or_raise()
        result = graph.send_message(
            account,
            to=params.get("to"),
            subject=params.get("subject"),
            body=params.get("body"),
        )
        result["_audit"] = {"status": "sent", "to": result["to"]}
        return result
