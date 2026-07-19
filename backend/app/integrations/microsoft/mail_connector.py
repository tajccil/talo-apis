"""Read-and-send Outlook mail over Microsoft Graph.

Low-level Graph calls, mirroring ``calendar_connector``: one shared circuit
breaker, a 10s timeout, and normalisation into the same shape the Gmail
connector returns so the automation layer can treat either provider the same.

``list_messages`` / ``read_message`` need ``Mail.Read``; ``send_message`` needs
``Mail.Send``. Both are delegated Graph permissions on the Microsoft grant.
"""
from __future__ import annotations

import requests

from app.integrations.core import token_manager
from app.integrations.core.circuit_breaker import CircuitBreaker, CircuitOpenError
from app.integrations.core.permission_policy import (
    IntegrationError,
    NotConnectedError,
    UpstreamServiceError,
)

_GRAPH_MESSAGES = "https://graph.microsoft.com/v1.0/me/messages"
_GRAPH_SEND = "https://graph.microsoft.com/v1.0/me/sendMail"
GRAPH_TIMEOUT_SECONDS = 10

_breaker = CircuitBreaker(fail_max=3, reset_timeout=30.0, name="microsoft-graph-mail")


def _access_token(account) -> str:
    if not account or not account.encrypted_refresh_token:
        raise NotConnectedError("No Microsoft refresh token stored; reconnect required.",
                                provider="microsoft", service="outlook_mail")
    token = token_manager.get_access_token(account)
    if not token:
        raise NotConnectedError("Microsoft did not return an access token; reconnect required.",
                                provider="microsoft", service="outlook_mail")
    return token


def _wrap_graph(fn, *args):
    try:
        return _breaker.call(fn, *args)
    except CircuitOpenError as exc:
        raise UpstreamServiceError(
            "Outlook mail is temporarily unavailable. Please try again shortly.",
            provider="microsoft", service="outlook_mail",
        ) from exc
    except requests.exceptions.Timeout as exc:
        raise UpstreamServiceError(
            "Microsoft Graph timed out. Please try again.",
            provider="microsoft", service="outlook_mail",
        ) from exc
    except requests.RequestException as exc:
        raise UpstreamServiceError(
            "Microsoft Graph request failed. Please try again.",
            provider="microsoft", service="outlook_mail",
        ) from exc


def _normalize(message: dict) -> dict:
    sender = ((message.get("from") or {}).get("emailAddress") or {})
    return {
        "id": message.get("id"),
        "subject": message.get("subject"),
        "from": sender.get("address"),
        "from_name": sender.get("name"),
        "received_at": message.get("receivedDateTime"),
        "is_read": message.get("isRead"),
        "snippet": message.get("bodyPreview"),
        "provider": "microsoft",
    }


def _do_list(access_token: str, search: str | None, unread_only: bool, top: int) -> list[dict]:
    params: dict = {
        "$select": "id,subject,from,receivedDateTime,isRead,bodyPreview",
        "$top": max(1, min(int(top or 10), 25)),
    }
    if search:
        # $search cannot be combined with $orderby on Graph messages.
        params["$search"] = f'"{search}"'
    else:
        params["$orderby"] = "receivedDateTime desc"
        if unread_only:
            params["$filter"] = "isRead eq false"

    resp = requests.get(
        _GRAPH_MESSAGES,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Prefer": 'outlook.timezone="UTC"',
            # Required by Graph whenever $search is used.
            "ConsistencyLevel": "eventual",
        },
        params=params,
        timeout=GRAPH_TIMEOUT_SECONDS,
    )
    resp.raise_for_status()
    return resp.json().get("value", [])


def list_messages(account, *, search=None, unread_only=False, max_results=10) -> list[dict]:
    token = _access_token(account)
    raw = _wrap_graph(_do_list, token, search, unread_only, max_results)
    return [_normalize(m) for m in raw]


def _do_count(access_token: str, unread_only: bool) -> int:
    """The TRUE total via Graph's ``$count=true`` (``@odata.count``), which
    reflects the whole matching set regardless of ``$top`` -- never
    ``len()`` of a capped listing page (see ``count_messages`` docstring).
    ``$top=1`` keeps this a cheap single call; the messages themselves are
    never needed. ``ConsistencyLevel: eventual`` is required by Graph
    whenever ``$count`` is used, same as the existing ``$search`` call above.
    """
    params: dict = {"$count": "true", "$top": "1", "$select": "id"}
    if unread_only:
        params["$filter"] = "isRead eq false"
    resp = requests.get(
        _GRAPH_MESSAGES,
        headers={
            "Authorization": f"Bearer {access_token}",
            "ConsistencyLevel": "eventual",
        },
        params=params,
        timeout=GRAPH_TIMEOUT_SECONDS,
    )
    resp.raise_for_status()
    return resp.json().get("@odata.count", 0)


def count_messages(account, *, unread_only=False) -> int:
    token = _access_token(account)
    return _wrap_graph(_do_count, token, unread_only)


def _do_read(access_token: str, message_id: str) -> dict:
    resp = requests.get(
        f"{_GRAPH_MESSAGES}/{message_id}",
        headers={"Authorization": f"Bearer {access_token}"},
        params={"$select": "id,subject,from,receivedDateTime,isRead,body,bodyPreview"},
        timeout=GRAPH_TIMEOUT_SECONDS,
    )
    resp.raise_for_status()
    return resp.json()


def read_message(account, message_id: str) -> dict:
    if not message_id:
        raise IntegrationError("'message_id' is required.")
    token = _access_token(account)
    raw = _wrap_graph(_do_read, token, message_id)
    summary = _normalize(raw)
    summary["body"] = (raw.get("body") or {}).get("content")
    return summary


def _do_send(access_token: str, payload: dict) -> int:
    resp = requests.post(
        _GRAPH_SEND,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=GRAPH_TIMEOUT_SECONDS,
    )
    resp.raise_for_status()
    return resp.status_code


def send_message(account, *, to, subject, body) -> dict:
    recipients = to if isinstance(to, list) else [to]
    recipients = [r for r in recipients if r]
    if not recipients:
        raise IntegrationError("At least one recipient is required.")

    payload = {
        "message": {
            "subject": subject or "",
            "body": {"contentType": "Text", "content": body or ""},
            "toRecipients": [{"emailAddress": {"address": r}} for r in recipients],
        },
        "saveToSentItems": True,
    }
    token = _access_token(account)
    _wrap_graph(_do_send, token, payload)  # Graph returns 202 Accepted, no body
    return {"status": "sent", "to": recipients, "provider": "microsoft"}
