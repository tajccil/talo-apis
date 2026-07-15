"""Central configuration, loaded from environment variables.

No secrets are hard-coded here. Every sensitive value comes from the
environment (see backend/.env.example). This module is import-safe even when
optional values are missing so the app can boot and report misconfiguration
through /api/health instead of crashing.
"""
from __future__ import annotations

import os

from dotenv import load_dotenv

# Load backend/.env (and a repo-root .env if present) without overriding real env.
load_dotenv()


def _bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _csv(name: str) -> list[str]:
    raw = os.getenv(name, "")
    return [item.strip() for item in raw.split(",") if item.strip()]


def _host_map(name: str) -> dict[str, str]:
    """Parse 'host1=origin1,host2=origin2' into a dict. Used to map the backend
    Host a request arrived on to the frontend origin that deployment serves,
    without hardcoding any domain name in source (see client_redirect.py)."""
    result: dict[str, str] = {}
    for pair in _csv(name):
        if "=" not in pair:
            continue
        host, origin = pair.split("=", 1)
        host, origin = host.strip(), origin.strip()
        if host and origin:
            result[host] = origin
    return result


class Config:
    # --- Core Flask ---
    SECRET_KEY = os.getenv("SECRET_KEY", "dev-insecure-change-me")

    # --- Database (MongoDB) ---
    MONGODB_SETTINGS = {
        "host": os.getenv("MONGODB_URI", "mongodb://localhost:27017/automation_hub"),
    }

    # --- Product identity / frontend ---
    GOOGLE_APP_NAME = os.getenv("GOOGLE_APP_NAME", "Google Automation Hub")
    FRONTEND_URL = os.getenv("FRONTEND_URL", "http://localhost:5173")
    ALLOWED_ORIGINS = _csv("GOOGLE_ALLOWED_ORIGINS") or [FRONTEND_URL]
    # Fallback used ONLY when no return_to/Origin/Referer was captured for a
    # request (stale client, stripped headers, or an error before OAuth state
    # is even decoded): maps the backend Host a request arrived on to the
    # frontend origin that same deployment serves, e.g.
    # "apis.talo.cortexcraft.com=https://talo.cortexcraft.com,localhost:8081=http://localhost:8081".
    # Keeps per-deployment domains out of source (see client_redirect.py).
    FRONTEND_URL_BY_HOST = _host_map("FRONTEND_URL_BY_HOST")

    # --- Google OAuth (server-side only; never exposed to the browser) ---
    GOOGLE_OAUTH_CLIENT_ID = os.getenv("GOOGLE_OAUTH_CLIENT_ID", "")
    GOOGLE_OAUTH_CLIENT_SECRET = os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", "")
    GOOGLE_OAUTH_REDIRECT_URI = os.getenv(
        "GOOGLE_OAUTH_REDIRECT_URI", "http://localhost:5000/api/google/oauth/callback"
    )
    # Optional: iOS OAuth client id (id_token aud on native iOS sign-in).
    GOOGLE_IOS_CLIENT_ID = os.getenv("GOOGLE_IOS_CLIENT_ID", "")

    # --- Microsoft Entra / Graph OAuth (server-side only; US-E1-API-3) ---
    MICROSOFT_OAUTH_CLIENT_ID = os.getenv("MICROSOFT_OAUTH_CLIENT_ID", "")
    MICROSOFT_OAUTH_CLIENT_SECRET = os.getenv("MICROSOFT_OAUTH_CLIENT_SECRET", "")
    # "common" allows any Microsoft (work/school/personal) account; a specific
    # tenant id locks sign-in to one organisation.
    MICROSOFT_TENANT_ID = os.getenv("MICROSOFT_TENANT_ID", "common")
    MICROSOFT_OAUTH_REDIRECT_URI = os.getenv(
        "MICROSOFT_OAUTH_REDIRECT_URI", "http://localhost:5000/api/microsoft/oauth/callback"
    )

    # --- Apple Sign-In (native id_token verification; US-E1-API-4) ---
    APPLE_CLIENT_ID = os.getenv("APPLE_CLIENT_ID", "")

    # --- Token encryption (Fernet key; never exposed) ---
    GOOGLE_TOKEN_ENCRYPTION_KEY = os.getenv("GOOGLE_TOKEN_ENCRYPTION_KEY", "")

    # --- Maps (API key; used server-side only, proxied to the browser) ---
    GOOGLE_MAPS_API_KEY = os.getenv("GOOGLE_MAPS_API_KEY", "")

    # --- Chat attachments (US-E0-API-2) ---
    # Local-disk storage for the pilot; extraction of the file is US-E8-API-1.
    _UPLOAD_ROOT = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "uploads"
    )
    CHAT_UPLOAD_DIR = os.getenv("CHAT_UPLOAD_DIR", os.path.join(_UPLOAD_ROOT, "chat_attachments"))
    CHAT_ATTACHMENT_MAX_BYTES = int(os.getenv("CHAT_ATTACHMENT_MAX_BYTES", str(10 * 1024 * 1024)))
    # Hard request cap (DoS guard). Attachments are the only upload today; JSON
    # requests are far smaller, so a global 10MB cap is safe.
    MAX_CONTENT_LENGTH = CHAT_ATTACHMENT_MAX_BYTES

    # --- LLM assist: natural-language -> tool parameters (provider: Google Gemini) ---
    GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "") or os.getenv("LLM_API_KEY", "")
    GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-pro")
    # Low-latency model for the interactive structured calls a chat turn makes
    # back-to-back (tool routing, field extraction, question phrasing, follow-up
    # suggestions). These are simple JSON tasks that don't need the slow
    # "thinking" pro model, so the fast tier keeps the chat responsive. Vision /
    # document reading stays on GEMINI_MODEL for quality.
    LLM_FAST_MODEL = os.getenv("LLM_FAST_MODEL", "gemini-3.1-flash-lite")
    LLM_ASSIST_ENABLED = _bool("LLM_ASSIST_ENABLED", True)
    LLM_TIMEOUT_SECONDS = int(os.getenv("LLM_TIMEOUT_SECONDS", "20"))
    DEFAULT_TIMEZONE = os.getenv("DEFAULT_TIMEZONE", "UTC")

    # --- Long-term memory + cross-conversation semantic retrieval ---
    # Self-hosted Qdrant (this app's MongoDB is plain self-hosted, not Atlas, so
    # there is no native vector search to lean on instead). Graceful-degrade by
    # design: everything reading these values must treat Qdrant being
    # unreachable as "no retrieval," never a 500 — see vector_search_service.
    QDRANT_URL = os.getenv("QDRANT_URL", "http://localhost:6333")
    QDRANT_API_KEY = os.getenv("QDRANT_API_KEY", "")
    QDRANT_COLLECTION = os.getenv("QDRANT_COLLECTION", "conversation_embeddings")
    QDRANT_TIMEOUT_SECONDS = int(os.getenv("QDRANT_TIMEOUT_SECONDS", "5"))
    MEMORY_RETRIEVAL_ENABLED = _bool("MEMORY_RETRIEVAL_ENABLED", True)
    # gemini-embedding-001 -> reuses the same GEMINI_API_KEY already configured
    # above rather than adding a second LLM provider. Its native output is
    # 3072-dim; requested truncated to 768 via `outputDimensionality` (Gemini's
    # Matryoshka support) to keep the Qdrant collection small. (text-embedding-004,
    # the older fixed-768-dim model, returns 404 on current API keys/versions.)
    EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "gemini-embedding-001")
    EMBEDDING_DIMENSION = int(os.getenv("EMBEDDING_DIMENSION", "768"))
    SUMMARY_REGEN_EVERY_N_MESSAGES = int(os.getenv("SUMMARY_REGEN_EVERY_N_MESSAGES", "8"))
    CONVERSATION_IDLE_MINUTES = int(os.getenv("CONVERSATION_IDLE_MINUTES", "30"))
    MEMORY_MIN_CONFIDENCE = float(os.getenv("MEMORY_MIN_CONFIDENCE", "0.5"))
    MEMORY_RETRIEVAL_TOP_K = int(os.getenv("MEMORY_RETRIEVAL_TOP_K", "5"))

    # --- Feature flags ---
    GOOGLE_AUTOMATION_ENABLED = _bool("GOOGLE_AUTOMATION_ENABLED", True)
    GOOGLE_MCP_ENABLED = _bool("GOOGLE_MCP_ENABLED", False)

    # --- App session (httpOnly cookie; NOT a Google token) ---
    APP_JWT_SECRET = os.getenv("APP_JWT_SECRET") or SECRET_KEY
    APP_JWT_TTL_SECONDS = int(os.getenv("APP_JWT_TTL_SECONDS", "604800"))  # 7 days
    SESSION_COOKIE_NAME = os.getenv("SESSION_COOKIE_NAME", "gah_session")
    SESSION_COOKIE_SECURE = _bool("SESSION_COOKIE_SECURE", False)
    SESSION_COOKIE_SAMESITE = os.getenv("SESSION_COOKIE_SAMESITE", "Lax")
    # Cookie Domain OVERRIDE. Normally leave this UNSET: session.py derives the
    # right domain from the live request -- host-only for a same-origin or
    # localhost deployment, and the shared PARENT domain when the SPA and the
    # API sit on different subdomains (e.g. SPA on talo.cortexcraft.com, API/
    # OAuth callback on apis.talo.cortexcraft.com -> talo.cortexcraft.com) so the
    # session the API subdomain issues is presented to the SPA subdomain.
    # Without a shared domain the cookie is scoped to the API host alone, the
    # SPA's /api/auth/me comes back 401, and the app bounces /dashboard -> /.
    # Set this only to force a specific domain (exotic multi-label TLDs, etc.).
    SESSION_COOKIE_DOMAIN = os.getenv("SESSION_COOKIE_DOMAIN") or None

    # --- OAuth transaction security ---
    OAUTH_STATE_TTL_SECONDS = int(os.getenv("OAUTH_STATE_TTL_SECONDS", "600"))

    # --- API docs ---
    # Serves Swagger UI at /api/docs and the spec at /api/openapi.json. Both are
    # unauthenticated and expose the full route surface; set false to disable.
    ENABLE_API_DOCS = _bool("ENABLE_API_DOCS", True)

    # --- Dev OAuth harness ---
    # Serves /api/dev/login, a browser page that registers a user and drives the
    # Microsoft connect flow. It mints session tokens from a form, so it defaults
    # off and must never be enabled in production.
    ENABLE_DEV_LOGIN_PAGE = _bool("ENABLE_DEV_LOGIN_PAGE", False)

    # --- Email/password auth (US-E1-API-1) ---
    # HIBP breach check on signup/reset; disabled in tests for determinism.
    PASSWORD_BREACH_CHECK_ENABLED = _bool("PASSWORD_BREACH_CHECK_ENABLED", True)

    # --- Transactional email (password reset) ---
    # Any standard SMTP relay works (SES, SendGrid, Mailgun, Gmail SMTP, ...).
    # Leave SMTP_HOST unset to keep the local-dev fallback: the reset link is
    # just logged instead of emailed.
    SMTP_HOST = os.getenv("SMTP_HOST", "")
    SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
    SMTP_USERNAME = os.getenv("SMTP_USERNAME", "")
    SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
    SMTP_FROM_EMAIL = os.getenv("SMTP_FROM_EMAIL", "no-reply@talo.app")
    SMTP_USE_TLS = _bool("SMTP_USE_TLS", True)

    # --- Rate limiting ---
    RATELIMIT_STORAGE_URI = os.getenv("RATELIMIT_STORAGE_URI", "memory://")
    # Auth endpoints: 5 req/min/IP per NFR (US-E1-API-2). Env-overridable if the
    # multi-provider connect flow proves too tight in practice.
    OAUTH_RATE_LIMIT = os.getenv("OAUTH_RATE_LIMIT", "5 per minute")
    AUTOMATION_RATE_LIMIT = os.getenv("AUTOMATION_RATE_LIMIT", "60 per minute")
    # Auth endpoints are more sensitive than the general OAuth flow (NFR / CAT 02).
    AUTH_PASSWORD_RATE_LIMIT = os.getenv("AUTH_PASSWORD_RATE_LIMIT", "5 per minute")

    @classmethod
    def missing_required(cls) -> list[str]:
        """Return the list of required settings that are not configured."""
        required = {
            "GOOGLE_OAUTH_CLIENT_ID": cls.GOOGLE_OAUTH_CLIENT_ID,
            "GOOGLE_OAUTH_CLIENT_SECRET": cls.GOOGLE_OAUTH_CLIENT_SECRET,
            "GOOGLE_OAUTH_REDIRECT_URI": cls.GOOGLE_OAUTH_REDIRECT_URI,
            "GOOGLE_TOKEN_ENCRYPTION_KEY": cls.GOOGLE_TOKEN_ENCRYPTION_KEY,
        }
        return [name for name, value in required.items() if not value]


class TestConfig(Config):
    TESTING = True
    # Tests assert the deterministic router + clarifier behavior and must never
    # make live LLM network calls (results would be non-deterministic/flaky).
    LLM_ASSIST_ENABLED = False
    GEMINI_API_KEY = ""
    # Never hit the live HIBP API from the test suite.
    PASSWORD_BREACH_CHECK_ENABLED = False
    # mongo_client_class is resolved at test time to avoid importing mongomock in production.
    MONGODB_SETTINGS = {
        "host": "localhost",
        "port": 27017,
        "db": "test_automation_hub",
        "_use_mock": True,
    }
    RATELIMIT_STORAGE_URI = "memory://"
    RATELIMIT_ENABLED = False
    # Real in-process client (not a hand-rolled fake) — exercises the actual
    # qdrant-client wire/query code, just with no Docker/network needed.
    QDRANT_URL = ":memory:"
    GOOGLE_TOKEN_ENCRYPTION_KEY = os.getenv("GOOGLE_TOKEN_ENCRYPTION_KEY", "")
    GOOGLE_OAUTH_CLIENT_ID = os.getenv("GOOGLE_OAUTH_CLIENT_ID", "test-client-id")
    GOOGLE_OAUTH_CLIENT_SECRET = os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", "test-secret")
    GOOGLE_OAUTH_REDIRECT_URI = "http://localhost:5000/api/google/oauth/callback"
    SECRET_KEY = "test-secret-key"
    APP_JWT_SECRET = "test-jwt-secret"
