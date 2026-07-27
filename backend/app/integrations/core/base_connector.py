"""Common connector interface every provider/service implements.

The 8-method contract from the spec lives here. `GoogleConnector` implements the
generic behavior (status, permissions, dispatch, audit) so each Google service
connector only declares its capabilities and read/preview/execute handlers.

Action handler naming convention on subclasses:
    read_<action>(params)     -> dict          (no side effects)
    preview_<action>(params)  -> dict           (no side effects; for confirmation)
    execute_<action>(params)  -> dict           (performs the write; only after approval)
"""
from __future__ import annotations

from abc import ABC, abstractmethod
import json
import logging

from google.oauth2.credentials import Credentials
from googleapiclient.errors import HttpError
from googleapiclient.discovery import build
import requests

from app.integrations.core import audit_service, scope_registry, token_manager
from app.services import activity_log_service
from app.integrations.core import permission_policy as pp

READ = "read"
WRITE = "write"

log = logging.getLogger(__name__)


class BaseConnector(ABC):
    """Provider-neutral connector.

    Status, permissions, dispatch, and audit live here and work for any provider.
    A provider subclass supplies only its API client and its error translation --
    see ``GoogleConnector`` and ``MicrosoftConnector``.
    """

    key: str = "base"
    label: str = "Base"
    provider: str = "google"
    provider_label: str = "the provider"  # used in user-facing upstream errors
    service_key: str | None = None

    # Subclasses declare: [{"name","mode","description","params": {...}}]
    CAPABILITIES: list[dict] = []

    def __init__(self, user):
        self.user = user

    # --- account / permissions ---
    def account(self):
        return pp.get_connected_account(self.user, self.provider)

    def validate_permissions(self, action: str | None = None) -> None:
        """Checks the service is connected. When ``action`` names a capability
        that declares its own ``"scopes"`` (a stronger permission than the
        service's baseline, e.g. Gmail's ``send_message`` needing
        ``gmail.send`` on top of the readonly scope that makes the service
        count as "connected" at all), that specific scope list is checked
        too — so a missing elevated permission is caught here, before the
        provider's own API call, rather than surfacing as a raw upstream 403.
        """
        pp.require_connected_service(self.user, self.service_key)
        if action is not None:
            cap = self._capabilities_index().get(action)
            scopes = cap.get("scopes") if cap else None
            if scopes:
                pp.require_scopes(self.user, self.service_key, scopes)

    def connect(self) -> dict:
        svc = scope_registry.get_service(self.service_key)
        return {
            "service": self.service_key,
            "requires_oauth": svc.requires_oauth,
            "scopes": list(svc.scopes),
        }

    def disconnect(self) -> dict:
        account = self.account()
        if account:
            token_manager.forget_service_scopes(account, self.service_key)
        return {"service": self.service_key, "disconnected": True}

    def connection_status(self) -> dict:
        svc = scope_registry.get_service(self.service_key)
        account = self.account()
        connected = pp.has_service(self.user, self.service_key)
        granted = []
        if account:
            svc_scopes = set(svc.scopes)
            granted = [s for s in (account.granted_scopes or []) if s in svc_scopes]
        return {
            "service": self.service_key,
            "label": svc.label,
            "description": svc.description,
            "provider": svc.provider,
            "requires_oauth": svc.requires_oauth,
            "connected": connected,
            "status": (account.connection_status if account and connected else "not_connected"),
            "granted_scopes": granted,
            "last_synced_at": (account.updated_at.isoformat() if account and account.updated_at else None),
        }

    def list_capabilities(self) -> list[dict]:
        return [dict(cap) for cap in self.CAPABILITIES]

    def _access_token(self) -> str:
        account = pp.require_connected_service(self.user, self.service_key)
        return token_manager.get_access_token(account)

    def _retry_with_fresh_token(self) -> bool:
        """Invalidate this account's cached access token so a retry mints a new one.

        A 401 means the provider rejected the request before doing anything, so
        retrying once after forcing a fresh token is safe for reads and writes
        alike. Returns False (no retry) if there's no account to invalidate.
        """
        account = self.account()
        if account is None:
            return False
        token_manager.invalidate_access_token(account)
        return True

    # --- action dispatch ---
    def _capabilities_index(self) -> dict:
        return {cap["name"]: cap for cap in self.CAPABILITIES}

    def _capability(self, action: str) -> dict:
        cap = self._capabilities_index().get(action)
        if cap is None:
            raise pp.IntegrationError(f"Unknown action '{action}' for connector '{self.key}'.")
        return cap

    def _handler(self, prefix: str, action: str):
        handler = getattr(self, f"{prefix}_{action.replace('.', '_')}", None)
        if handler is None:
            raise pp.IntegrationError(f"Action '{action}' has no {prefix} handler.")
        return handler

    def _run_handler(self, prefix: str, action: str, params: dict) -> dict:
        try:
            return self._handler(prefix, action)(params)
        except pp.IntegrationError:
            raise
        except requests.exceptions.HTTPError as exc:
            if getattr(exc.response, "status_code", None) == 401 and self._retry_with_fresh_token():
                log.info("connector: retrying %s.%s after a 401", self.key, action)
                try:
                    result = self._handler(prefix, action)(params)
                    log.info("connector: retry succeeded for %s.%s", self.key, action)
                    return result
                except requests.exceptions.HTTPError as retry_exc:
                    log.warning("connector: retry failed for %s.%s", self.key, action)
                    raise self._requests_http_error(retry_exc) from retry_exc
            # A response WAS received (4xx/5xx) — surface the provider's real
            # message instead of the generic "could not reach" (no response).
            raise self._requests_http_error(exc) from exc
        except requests.RequestException as exc:
            raise pp.UpstreamServiceError(
                f"{self.label} could not reach {self.provider_label}. Please try again.",
                provider=self.provider,
                service=self.service_key,
            ) from exc

    def _requests_http_error(self, exc: requests.exceptions.HTTPError) -> pp.UpstreamServiceError:
        """Turn a `requests` 4xx/5xx into a user-facing message carrying Google's detail.

        Google REST errors arrive either as ``{"error": {"message": ...}}`` or, for
        the Routes matrix endpoint, as a bare list ``[{"error": {...}}, ...]``.
        """
        resp = exc.response
        status = getattr(resp, "status_code", None)
        detail = None
        try:
            parsed = resp.json()
            if isinstance(parsed, list):
                parsed = next((c for c in parsed if isinstance(c, dict) and c.get("error")), None)
            if isinstance(parsed, dict):
                error = parsed.get("error")
                detail = error.get("message") if isinstance(error, dict) else (error or parsed.get("message"))
        except Exception:
            detail = None

        message = f"{self.label} returned an error"
        if status:
            message += f" ({status})"
        message += f": {str(detail)[:300]}" if detail else ". Please try again."
        return pp.UpstreamServiceError(
            message,
            provider=self.provider,
            service=self.service_key,
            upstream_status=status,
        )

    # Build a compact, content-free summary for the audit log. Never stores
    # email bodies, snippets, or raw payloads -- only counts, ids, and scalars.
    _AUDIT_SKIP_KEYS = {"body", "snippet", "raw", "html", "text", "content", "messages_full"}

    def _result_audit(self, result):
        if isinstance(result, dict):
            if "_audit" in result:
                return result["_audit"]
            meta = {}
            for key, value in result.items():
                if key in self._AUDIT_SKIP_KEYS:
                    continue
                if isinstance(value, list):
                    meta[key] = f"{len(value)} items"
                elif isinstance(value, (str, int, float, bool)) or value is None:
                    meta[key] = value
                else:
                    meta[key] = type(value).__name__
            return meta
        if isinstance(result, list):
            return {"count": len(result)}
        return {"ok": True}

    def execute_read_action(self, action: str, params: dict | None = None) -> dict:
        params = params or {}
        if self._capability(action)["mode"] != READ:
            raise pp.IntegrationError(f"Action '{action}' is not a read action.")
        self.validate_permissions(action)
        result = self._run_handler("read", action, params)
        audit_service.record(
            user_id=self.user.id,
            action_name=f"{self.key}.{action}",
            connector=self.key,
            request=params,
            result=self._result_audit(result),
            confirmation_required=False,
            confirmed_by_user=False,
        )
        return result

    def prepare_write_action(self, action: str, params: dict | None = None) -> dict:
        params = params or {}
        if self._capability(action)["mode"] != WRITE:
            raise pp.IntegrationError(f"Action '{action}' is not a write action.")
        self.validate_permissions(action)
        preview = self._run_handler("preview", action, params)
        preview_meta = {"preview_fields": sorted(preview.keys())} if isinstance(preview, dict) else {"preview": "generated"}
        audit_service.record(
            user_id=self.user.id,
            action_name=f"{self.key}.{action}.preview",
            connector=self.key,
            request=params,
            result=preview_meta,
            confirmation_required=True,
            confirmed_by_user=False,
        )
        return {
            "connector": self.key,
            "action": action,
            "requires_confirmation": True,
            "preview": preview,
            "params": params,
        }

    def execute_approved_action(self, action: str, params: dict | None = None, confirmed: bool = False) -> dict:
        params = params or {}
        if self._capability(action)["mode"] != WRITE:
            raise pp.IntegrationError(f"Action '{action}' is not a write action.")
        if not confirmed:
            raise pp.ConfirmationRequiredError(
                f"Action '{action}' requires explicit user confirmation before execution."
            )
        self.validate_permissions(action)
        result = self._run_handler("execute", action, params)
        audit_service.record(
            user_id=self.user.id,
            action_name=f"{self.key}.{action}",
            connector=self.key,
            request=params,
            result=self._result_audit(result),
            confirmation_required=True,
            confirmed_by_user=True,
        )
        # Epic E5 — a second, narrower, user-facing log alongside the audit
        # trail above (never replacing it). A no-op for any (connector, action)
        # not on activity_log_service's explicit list, so reads/previews
        # (which never reach this method at all) and unlisted write actions
        # are naturally excluded.
        activity_log_service.record_write(self.user, self.key, action, result)
        return result


class GoogleConnector(BaseConnector):
    """Google services: discovery-built API clients and googleapiclient errors."""

    provider = "google"
    provider_label = "Google"
    google_api: str | None = None
    google_api_version: str | None = None

    def _service(self):
        creds = Credentials(token=self._access_token())
        return build(self.google_api, self.google_api_version, credentials=creds, cache_discovery=False)

    def _run_handler(self, prefix: str, action: str, params: dict) -> dict:
        # googleapiclient raises HttpError, which the generic handler cannot know
        # about. Everything else (requests, IntegrationError) is handled upstream,
        # including the base class's own 401-retry for requests-based providers.
        try:
            return super()._run_handler(prefix, action, params)
        except HttpError as exc:
            status = getattr(getattr(exc, "resp", None), "status", None)
            if status == 401 and self._retry_with_fresh_token():
                log.info("connector: retrying %s.%s after a 401", self.key, action)
                try:
                    result = super()._run_handler(prefix, action, params)
                    log.info("connector: retry succeeded for %s.%s", self.key, action)
                    return result
                except HttpError as retry_exc:
                    log.warning("connector: retry failed for %s.%s", self.key, action)
                    raise self._upstream_error(retry_exc) from retry_exc
            raise self._upstream_error(exc) from exc

    def _upstream_error(self, exc: HttpError) -> pp.IntegrationError:
        status = getattr(getattr(exc, "resp", None), "status", None)
        detail = None
        try:
            raw = exc.content.decode("utf-8") if isinstance(exc.content, bytes) else str(exc.content)
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                error = parsed.get("error")
                if isinstance(error, dict):
                    detail = error.get("message")
        except Exception:
            detail = None

        # Google's 403 for a missing OAuth scope. Drop only this service's
        # scopes (not the whole grant from tokeninfo — access tokens can be a
        # subset and a full replace was wiping Gmail after a Calendar 403).
        if status == 403 and detail and "insufficient authentication scopes" in detail.lower():
            account = self.account()
            if account is not None:
                try:
                    token_manager.forget_service_scopes(account, self.service_key)
                except Exception:
                    log.warning(
                        "connector: failed to drop scopes for %s after 403",
                        self.service_key,
                        exc_info=True,
                    )
            return pp.MissingScopeError(
                f"{self.label} needs a fresh Link in Connect Apps — the current Google token "
                "is missing the permission this action needs. Tap Link again and approve access.",
                service=self.service_key,
            )

        message = f"{self.label} returned an error"
        if status:
            message += f" ({status})"
        if detail:
            message += f": {str(detail)[:300]}"
        else:
            message += ". Please try again."

        return pp.UpstreamServiceError(
            message,
            provider=self.provider,
            service=self.service_key,
            upstream_status=status,
        )
