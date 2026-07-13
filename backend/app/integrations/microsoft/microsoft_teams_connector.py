"""Microsoft Teams connector: read chats/teams and send messages.

Read surface (Chat.Read, Team.ReadBasic.All, Channel.ReadBasic.All): list the
user's chats, read a chat's messages, list joined teams. Write surface
(ChatMessage.Send, ChannelMessage.Send): post to a chat or to a team channel --
both go through preview + explicit approval.

NOTE: every Teams Graph permission here requires Global Admin consent on the app
registration. See documentation on Azure app setup.
"""
from __future__ import annotations

from app.integrations.core.base_connector import READ, WRITE
from app.integrations.core.permission_policy import IntegrationError
from app.integrations.microsoft.graph_client import clamp_top
from app.integrations.microsoft.outlook_calendar_connector import MicrosoftConnector


def _normalize_chat(chat: dict) -> dict:
    return {
        "id": chat.get("id"),
        "topic": chat.get("topic"),
        "chat_type": chat.get("chatType"),
        "last_updated": chat.get("lastUpdatedDateTime"),
        "provider": "microsoft",
    }


def _normalize_message(msg: dict) -> dict:
    body = msg.get("body") or {}
    sender = ((msg.get("from") or {}).get("user") or {})
    return {
        "id": msg.get("id"),
        "from": sender.get("displayName"),
        "content": body.get("content"),
        "content_type": body.get("contentType"),
        "created_at": msg.get("createdDateTime"),
        "provider": "microsoft",
    }


def _normalize_team(team: dict) -> dict:
    return {
        "id": team.get("id"),
        "name": team.get("displayName"),
        "description": team.get("description"),
        "provider": "microsoft",
    }


class MicrosoftTeamsConnector(MicrosoftConnector):
    key = "microsoft_teams"
    label = "Microsoft Teams"
    service_key = "microsoft_teams"

    CAPABILITIES = [
        {"name": "list_chats", "mode": READ,
         "description": "List your recent Microsoft Teams chats.",
         "params": {"max_results": "int <= 50"}},
        {"name": "read_chat_messages", "mode": READ,
         "description": "Read messages in a Teams chat.",
         "params": {"chat_id": "string", "max_results": "int <= 50"}},
        {"name": "list_teams", "mode": READ,
         "description": "List the Teams you have joined.",
         "params": {}},
        {"name": "send_chat_message", "mode": WRITE,
         "description": "Send a message to a Teams chat. Requires explicit approval.",
         "params": {"chat_id": "string", "content": "string"}},
        {"name": "send_channel_message", "mode": WRITE,
         "description": "Post a message to a team channel. Requires explicit approval.",
         "params": {"team_id": "string", "channel_id": "string", "content": "string"}},
    ]

    # --- read ---
    def read_list_chats(self, params: dict) -> dict:
        data = self._graph().get(
            "/me/chats",
            params={"$top": clamp_top(params.get("max_results"), ceiling=50),
                    "$orderby": "lastMessagePreview/createdDateTime desc"},
        )
        chats = [_normalize_chat(c) for c in data.get("value", [])]
        return {"chats": chats, "count": len(chats)}

    def read_read_chat_messages(self, params: dict) -> dict:
        chat_id = params.get("chat_id")
        if not chat_id:
            raise IntegrationError("'chat_id' is required.")
        data = self._graph().get(
            f"/me/chats/{chat_id}/messages",
            params={"$top": clamp_top(params.get("max_results"), ceiling=50)},
        )
        messages = [_normalize_message(m) for m in data.get("value", [])]
        return {"chat_id": chat_id, "messages": messages, "count": len(messages)}

    def read_list_teams(self, params: dict) -> dict:
        data = self._graph().get("/me/joinedTeams")
        teams = [_normalize_team(t) for t in data.get("value", [])]
        return {"teams": teams, "count": len(teams)}

    # --- write: send chat message ---
    def preview_send_chat_message(self, params: dict) -> dict:
        return {
            "summary": "Send a Microsoft Teams chat message",
            "chat_id": params.get("chat_id"),
            "content": params.get("content"),
            "warning": "Approving this will post a real message to the Teams chat immediately.",
        }

    def execute_send_chat_message(self, params: dict) -> dict:
        chat_id = params.get("chat_id")
        content = (params.get("content") or "").strip()
        if not chat_id:
            raise IntegrationError("'chat_id' is required.")
        if not content:
            raise IntegrationError("'content' is required to send a message.")
        sent = self._graph().post(
            f"/chats/{chat_id}/messages", json={"body": {"content": content, "contentType": "text"}},
        )
        return {"status": "sent", "message_id": sent.get("id"), "chat_id": chat_id,
                "provider": "microsoft",
                "_audit": {"status": "sent", "chat_id": chat_id, "message_id": sent.get("id")}}

    # --- write: send channel message ---
    def preview_send_channel_message(self, params: dict) -> dict:
        return {
            "summary": "Post a message to a Microsoft Teams channel",
            "team_id": params.get("team_id"),
            "channel_id": params.get("channel_id"),
            "content": params.get("content"),
            "warning": "Approving this will post a real message to the team channel immediately.",
        }

    def execute_send_channel_message(self, params: dict) -> dict:
        team_id = params.get("team_id")
        channel_id = params.get("channel_id")
        content = (params.get("content") or "").strip()
        if not (team_id and channel_id):
            raise IntegrationError("'team_id' and 'channel_id' are required.")
        if not content:
            raise IntegrationError("'content' is required to send a message.")
        sent = self._graph().post(
            f"/teams/{team_id}/channels/{channel_id}/messages",
            json={"body": {"content": content, "contentType": "text"}},
        )
        return {"status": "sent", "message_id": sent.get("id"),
                "team_id": team_id, "channel_id": channel_id, "provider": "microsoft",
                "_audit": {"status": "sent", "team_id": team_id, "channel_id": channel_id,
                           "message_id": sent.get("id")}}
