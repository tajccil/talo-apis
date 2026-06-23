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


class Config:
    # --- Core Flask ---
    SECRET_KEY = os.getenv("SECRET_KEY", "dev-insecure-change-me")

    # --- Database ---
    SQLALCHEMY_DATABASE_URI = os.getenv(
        "DATABASE_URL",
        "postgresql+psycopg2://postgres:postgres@localhost:5432/automation_hub",
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}

    # --- Product identity / frontend ---
    GOOGLE_APP_NAME = os.getenv("GOOGLE_APP_NAME", "Google Automation Hub")
    FRONTEND_URL = os.getenv("FRONTEND_URL", "http://localhost:5173")
    ALLOWED_ORIGINS = _csv("GOOGLE_ALLOWED_ORIGINS") or [FRONTEND_URL]

    # --- Google OAuth (server-side only; never exposed to the browser) ---
    GOOGLE_OAUTH_CLIENT_ID = os.getenv("GOOGLE_OAUTH_CLIENT_ID", "")
    GOOGLE_OAUTH_CLIENT_SECRET = os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", "")
    GOOGLE_OAUTH_REDIRECT_URI = os.getenv(
        "GOOGLE_OAUTH_REDIRECT_URI", "http://localhost:5000/api/google/oauth/callback"
    )

    # --- Token encryption (Fernet key; never exposed) ---
    GOOGLE_TOKEN_ENCRYPTION_KEY = os.getenv("GOOGLE_TOKEN_ENCRYPTION_KEY", "")

    # --- Maps (API key; used server-side only, proxied to the browser) ---
    GOOGLE_MAPS_API_KEY = os.getenv("GOOGLE_MAPS_API_KEY", "")

    # --- LLM assist: natural-language -> tool parameters (provider: Google Gemini) ---
    # When GEMINI_API_KEY is set, /api/automation/interpret asks the model to pick a
    # tool and fill its JSON parameters. Without a key it silently falls back to the
    # deterministic keyword router. The key is server-side only; never sent to the browser.
    GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "") or os.getenv("LLM_API_KEY", "")
    GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-pro")
    LLM_ASSIST_ENABLED = _bool("LLM_ASSIST_ENABLED", True)
    LLM_TIMEOUT_SECONDS = int(os.getenv("LLM_TIMEOUT_SECONDS", "20"))
    DEFAULT_TIMEZONE = os.getenv("DEFAULT_TIMEZONE", "UTC")

    # --- Feature flags ---
    GOOGLE_AUTOMATION_ENABLED = _bool("GOOGLE_AUTOMATION_ENABLED", True)
    GOOGLE_MCP_ENABLED = _bool("GOOGLE_MCP_ENABLED", False)

    # --- App session (httpOnly cookie; NOT a Google token) ---
    APP_JWT_SECRET = os.getenv("APP_JWT_SECRET") or SECRET_KEY
    APP_JWT_TTL_SECONDS = int(os.getenv("APP_JWT_TTL_SECONDS", "604800"))  # 7 days
    SESSION_COOKIE_NAME = os.getenv("SESSION_COOKIE_NAME", "gah_session")
    SESSION_COOKIE_SECURE = _bool("SESSION_COOKIE_SECURE", False)
    SESSION_COOKIE_SAMESITE = os.getenv("SESSION_COOKIE_SAMESITE", "Lax")

    # --- OAuth transaction security ---
    OAUTH_STATE_TTL_SECONDS = int(os.getenv("OAUTH_STATE_TTL_SECONDS", "600"))

    # --- Rate limiting ---
    RATELIMIT_STORAGE_URI = os.getenv("RATELIMIT_STORAGE_URI", "memory://")
    OAUTH_RATE_LIMIT = os.getenv("OAUTH_RATE_LIMIT", "20 per minute")
    AUTOMATION_RATE_LIMIT = os.getenv("AUTOMATION_RATE_LIMIT", "60 per minute")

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
    SQLALCHEMY_DATABASE_URI = os.getenv(
        "TEST_DATABASE_URL", "sqlite+pysqlite:///:memory:"
    )
    RATELIMIT_STORAGE_URI = "memory://"
    RATELIMIT_ENABLED = False
    # The test fixture (tests/conftest.py) generates a valid Fernet key and
    # exports GOOGLE_TOKEN_ENCRYPTION_KEY before the app is created.
    GOOGLE_TOKEN_ENCRYPTION_KEY = os.getenv("GOOGLE_TOKEN_ENCRYPTION_KEY", "")
    GOOGLE_OAUTH_CLIENT_ID = os.getenv("GOOGLE_OAUTH_CLIENT_ID", "test-client-id")
    GOOGLE_OAUTH_CLIENT_SECRET = os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", "test-secret")
    GOOGLE_OAUTH_REDIRECT_URI = "http://localhost:5000/api/google/oauth/callback"
    SECRET_KEY = "test-secret-key"
    APP_JWT_SECRET = "test-jwt-secret"
