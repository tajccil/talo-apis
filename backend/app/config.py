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

    # --- Maps + Weather (API keys; used server-side only, never sent to the browser) ---
    # Maps key covers Places / Routes / Geocoding / Static Maps / distance-matrix.
    GOOGLE_MAPS_API_KEY = os.getenv("GOOGLE_MAPS_API_KEY", "")
    # Weather can use its OWN key (Google's Weather API must be enabled + allowed on
    # it). Falls back to the Maps key when unset, so single-key setups keep working.
    GOOGLE_WEATHER_API_KEY = os.getenv("GOOGLE_WEATHER_API_KEY") or GOOGLE_MAPS_API_KEY

    # --- Approximate IP geolocation (WEATHER-ONLY fallback) ---
    # When the browser can't provide a device position (e.g. no GPS on desktop, or
    # a blocked network-location provider), a WEATHER query would otherwise have to
    # ask "which city?". With this enabled the backend derives an APPROXIMATE
    # (city-level) location from the request IP so "what's the weather" still
    # answers for roughly-here. Deliberately NEVER used for "where am I" / exact
    # location, directions, or the travel planner — IP location is too coarse and
    # would violate the "current-location must be current" invariant (see
    # location_service.is_fresh). Best-effort: any failure just falls back to asking.
    IP_GEOLOCATION_ENABLED = _bool("IP_GEOLOCATION_ENABLED", True)
    # JSON endpoint with a `{ip}` placeholder; must return latitude/longitude (and
    # ideally a city name). Default is ipapi.co's free HTTPS endpoint (no key).
    IP_GEOLOCATION_URL = os.getenv("IP_GEOLOCATION_URL", "https://ipapi.co/{ip}/json/")
    IP_GEOLOCATION_TIMEOUT_SECONDS = int(os.getenv("IP_GEOLOCATION_TIMEOUT_SECONDS", "4"))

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

    # --- Voice: speech-to-text / text-to-speech (US-E6-API-1) ---
    # Pluggable provider behind app/integrations/voice. Default "stub" is a
    # deterministic, credential-free local provider: the endpoints are live and
    # the app boots with NO Google Speech credentials or SDKs. Set to "google"
    # (plus GOOGLE_SPEECH_CREDENTIALS + the optional client libs) to go live.
    # The default NEVER contacts Google.
    VOICE_PROVIDER = os.getenv("VOICE_PROVIDER", "stub")
    # Service-account JSON path for the future Google provider (ADC — Google's
    # speech libs authenticate via this, not an API key). Falls back to the
    # standard GOOGLE_APPLICATION_CREDENTIALS. Only consulted when
    # VOICE_PROVIDER=google; missing -> voice returns 503, app keeps running.
    GOOGLE_SPEECH_CREDENTIALS = os.getenv("GOOGLE_SPEECH_CREDENTIALS", "") or os.getenv(
        "GOOGLE_APPLICATION_CREDENTIALS", ""
    )
    # Decoded-audio cap on /transcribe and text cap on /synthesize.
    VOICE_MAX_AUDIO_BYTES = int(os.getenv("VOICE_MAX_AUDIO_BYTES", str(10 * 1024 * 1024)))
    VOICE_MAX_TEXT_CHARS = int(os.getenv("VOICE_MAX_TEXT_CHARS", "5000"))
    # Upstream provider timeout (seconds); paired with the shared circuit breaker.
    VOICE_TIMEOUT_SECONDS = int(os.getenv("VOICE_TIMEOUT_SECONDS", "10"))

    # --- Push notifications (US-E7-API-1) ---
    # Master switch for outbound push. Default OFF until FCM/APNs credentials
    # exist (blocked on Lucy hosting + FCM/APNs). While off, the device registry
    # endpoints stay live but every send is a structured "push disabled" no-op —
    # never a faked delivery (see app/push/push_client.py::DisabledPushClient).
    PUSH_ENABLED = _bool("PUSH_ENABLED", False)
    # Real delivery credentials, consulted ONLY when PUSH_ENABLED=True. Android via
    # FCM, iOS via APNs. Absent -> the real client is never selected and sends stay
    # disabled no-ops (a half-configured deployment degrades, never crashes).
    FCM_SERVER_KEY = os.getenv("FCM_SERVER_KEY", "")
    APNS_KEY_ID = os.getenv("APNS_KEY_ID", "")
    APNS_TEAM_ID = os.getenv("APNS_TEAM_ID", "")
    APNS_AUTH_KEY = os.getenv("APNS_AUTH_KEY", "")
    # Per-send upstream timeout (seconds); paired with the shared circuit breaker,
    # so an unresponsive FCM/APNs call fails closed instead of hanging the caller.
    PUSH_SEND_TIMEOUT_SECONDS = int(os.getenv("PUSH_SEND_TIMEOUT_SECONDS", "10"))
    # Max pushes per user per device-local calendar day (Feature 7: "capped at
    # 2/day"). Counted against PushNotificationLog rows for the device-local date.
    PUSH_DAILY_CAP = int(os.getenv("PUSH_DAILY_CAP", "2"))

    # --- Billing / day-7 paywall (US-E7-API-2) ---
    # Both paywall flags default OFF and MUST stay off in every committed config:
    # the mechanism is built end-to-end but gates NOBODY (including UAT) until the
    # product owner flips a flag. The API only surfaces booleans; no request is
    # blocked server-side, so enabling a flag can never break an existing endpoint.
    PAYWALL_NUDGE_ENABLED = _bool("PAYWALL_NUDGE_ENABLED", False)
    PAYWALL_HARD_BLOCK_ENABLED = _bool("PAYWALL_HARD_BLOCK_ENABLED", False)
    # Stripe credentials, consulted ONLY by the real client. Absent -> checkout
    # returns a controlled 503 and webhooks a 400; never a fabricated success.
    STRIPE_SECRET_KEY = os.getenv("STRIPE_SECRET_KEY", "")
    STRIPE_WEBHOOK_SECRET = os.getenv("STRIPE_WEBHOOK_SECRET", "")
    # The single subscription Price to check out (enough for the E2E test), plus
    # the Stripe-hosted-checkout return URLs.
    STRIPE_PRICE_ID = os.getenv("STRIPE_PRICE_ID", "")
    STRIPE_SUCCESS_URL = os.getenv("STRIPE_SUCCESS_URL", f"{FRONTEND_URL}/billing/success")
    STRIPE_CANCEL_URL = os.getenv("STRIPE_CANCEL_URL", f"{FRONTEND_URL}/billing/cancel")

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
    # Context-aware tool routing V2: reuse active result sets for analytical /
    # selection / correction follow-ups instead of fresh searches. Deterministic
    # short-circuits only (see app.automation.context_routing_v2). Kill-switch:
    # set CONTEXT_AWARE_TOOL_ROUTING_V2=false. Default on; disable if a deploy
    # needs instant rollback without a code revert.
    CONTEXT_AWARE_TOOL_ROUTING_V2 = _bool("CONTEXT_AWARE_TOOL_ROUTING_V2", True)
    # Shadow mode: classify + log V2 decisions without short-circuiting (legacy
    # router still executes). Useful for taj-dev disagreement review. Default off.
    CONTEXT_ROUTING_SHADOW = _bool("CONTEXT_ROUTING_SHADOW", False)
    # Age after which recent_result_sets entries are evicted (seconds). Analysis
    # may still reuse a slightly stale active set; destructive actions must not.
    CONTEXT_RESULT_SET_TTL_SECONDS = int(
        os.getenv("CONTEXT_RESULT_SET_TTL_SECONDS", str(2 * 60 * 60)),
    )
    # A bare acknowledgment ("no", "ok", "never mind") with nothing pending gets
    # this closing line straight away, instead of running the free-form,
    # LLM-backed context_reply path for it (see smalltalk.py / collect_service.py).
    CHAT_ACKNOWLEDGMENT_REPLY = os.getenv(
        "CHAT_ACKNOWLEDGMENT_REPLY",
        "No worries! Feel free to ask if there's anything else I can help with.",
    )

    # --- Daily Brief (US-E3-API-2) ---
    # Per-user/day cache TTL for the brief's weather + travel lookups, so a second
    # brief load doesn't re-pay the Weather/Routes round trip (NFR: brief <800ms
    # P95). 15 min balances the latency win against weather going stale over a day.
    BRIEF_CACHE_TTL_SECONDS = int(os.getenv("BRIEF_CACHE_TTL_SECONDS", "900"))
    # The full Daily Brief (GET /api/brief) fans its sections out concurrently
    # (calendar, weather, tasks, email, travel, reminders). This is the hard
    # per-section wall-clock budget: a provider slower than this is dropped from
    # the brief (that section degrades to empty/null) rather than blocking the
    # whole response. Keeps the brief responsive when one upstream is degraded.
    BRIEF_SECTION_TIMEOUT_SECONDS = float(os.getenv("BRIEF_SECTION_TIMEOUT_SECONDS", "6"))
    # Fan sections out on a thread pool (default). Set false to run them
    # sequentially — an escape hatch for constrained/debug environments; results
    # are identical either way.
    BRIEF_PARALLEL_ENABLED = _bool("BRIEF_PARALLEL_ENABLED", True)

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

    # --- Knowledge sync + retrieval (AI Executive Assistant memory) ---
    # Continuous background ingestion of connected-app data (Outlook Mail/Calendar/
    # Contacts, To Do, OneNote) into the SAME Qdrant collection used for
    # conversation memory, plus a cross-app knowledge graph (persons/projects/
    # links). Gated OFF by default and in tests: enabling it turns on Celery Beat
    # delta syncs and LLM knowledge extraction. Degrades exactly like the memory
    # stack — Qdrant/Gemini/broker being down never breaks a chat turn.
    KNOWLEDGE_SYNC_ENABLED = _bool("KNOWLEDGE_SYNC_ENABLED", False)
    # How often the Beat dispatcher scans for due per-user/source syncs.
    KNOWLEDGE_SYNC_INTERVAL_SECONDS = int(os.getenv("KNOWLEDGE_SYNC_INTERVAL_SECONDS", "300"))
    # Ongoing delta cadence per source once the initial backfill completes.
    KNOWLEDGE_SYNC_PERIOD_SECONDS = int(os.getenv("KNOWLEDGE_SYNC_PERIOD_SECONDS", "900"))
    # Graph delta page cap per sync tick (backfill politeness / throttle guard).
    KNOWLEDGE_SYNC_PAGE_CAP = int(os.getenv("KNOWLEDGE_SYNC_PAGE_CAP", "5"))
    # Calendar backfill window (days) for calendarView/delta.
    KNOWLEDGE_CALENDAR_BACKFILL_DAYS = int(os.getenv("KNOWLEDGE_CALENDAR_BACKFILL_DAYS", "90"))
    # Max stored raw body size per item (PII / storage-volume guard).
    KNOWLEDGE_MAX_BODY_CHARS = int(os.getenv("KNOWLEDGE_MAX_BODY_CHARS", "32000"))
    # Retrieval breadth for the knowledge-answer path (merges across all sources).
    KNOWLEDGE_RETRIEVAL_TOP_K = int(os.getenv("KNOWLEDGE_RETRIEVAL_TOP_K", "20"))
    # Per-source staleness thresholds (seconds): a recall answer served from the KB
    # older than this gets an "as of <time>" note and triggers a background re-sync.
    KNOWLEDGE_STALENESS_SECONDS = {
        "outlook_mail": 900,
        "outlook_calendar": 900,
        "microsoft_todo": 3600,
        "outlook_contacts": 86400,
        "onenote": 86400,
    }
    KNOWLEDGE_STALENESS_DEFAULT_SECONDS = int(os.getenv("KNOWLEDGE_STALENESS_DEFAULT_SECONDS", "3600"))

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

    # --- Environment ---
    # development | production. Honours APP_ENV, then FLASK_ENV, defaulting to
    # "production" (fail safe): anything not explicitly "development" is treated
    # as production, so dev-only surfaces stay off unless a deployment opts in.
    APP_ENV = (os.getenv("APP_ENV") or os.getenv("FLASK_ENV") or "production").strip().lower()
    IS_DEVELOPMENT = APP_ENV == "development"

    # --- API docs ---
    # Swagger UI (/api/docs, /api/swagger), the spec (/api/openapi.json) and the
    # route dump (/api/developer/routes) are unauthenticated and expose the full
    # route surface — DEV ONLY. Default follows APP_ENV: enabled in development,
    # disabled in production. Set ENABLE_API_DOCS explicitly to override.
    ENABLE_API_DOCS = _bool("ENABLE_API_DOCS", IS_DEVELOPMENT)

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

    # --- Async job queue (Celery + Redis) ---
    # LLM work (Gemini) is offloaded from HTTP workers to a Celery worker pool so a
    # slow ~20s call can never exhaust Gunicorn threads (the cause of 502s under
    # load). If Redis is unreachable the queue DEGRADES to inline execution (see
    # app/tasks/queue.py), mirroring the Qdrant "no-op when the backend is down"
    # pattern, so the app keeps working unchanged wherever Redis isn't deployed yet.
    REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6380/0")
    QUEUE_ENABLED = _bool("QUEUE_ENABLED", True)
    # Hard cap on concurrent Gemini calls: the "llm" Celery queue is served by a
    # worker started with --concurrency=MAX_CONCURRENT_LLM, so surplus jobs wait in
    # the queue instead of spawning unbounded parallel LLM requests.
    MAX_CONCURRENT_LLM = int(os.getenv("MAX_CONCURRENT_LLM", "5"))
    # Seconds a synchronous caller will block waiting on a queued job's result.
    QUEUE_TIMEOUT_SECONDS = int(os.getenv("QUEUE_TIMEOUT", "60"))
    # Automatic retries for transient LLM/network failures (timeout, 5xx, 429).
    # Validation/auth (4xx) errors are never retried.
    JOB_RETRIES = int(os.getenv("JOB_RETRIES", "3"))
    # SSE keep-alive heartbeat (seconds) for the job-stream relay endpoint.
    SSE_HEARTBEAT_SECONDS = int(os.getenv("SSE_HEARTBEAT", "15"))
    # Celery worker process count (consumed by the worker start command / compose).
    WORKER_COUNT = int(os.getenv("WORKER_COUNT", "1"))

    # --- Rate limiting ---
    # Prefer a shared store (Redis) so the limit is enforced ACROSS gunicorn
    # workers; "memory://" is per-process and does NOT enforce a global limit when
    # more than one worker runs. In prod, set RATELIMIT_STORAGE_URI to REDIS_URL
    # (docker-compose.prod.yml does this). Local dev stays memory:// unless set.
    RATELIMIT_STORAGE_URI = os.getenv("RATELIMIT_STORAGE_URI", "memory://")
    # Auth endpoints: 5 req/min/IP per NFR (US-E1-API-2). Env-overridable if the
    # multi-provider connect flow proves too tight in practice.
    OAUTH_RATE_LIMIT = os.getenv("OAUTH_RATE_LIMIT", "5 per minute")
    AUTOMATION_RATE_LIMIT = os.getenv("AUTOMATION_RATE_LIMIT", "60 per minute")
    # Auth endpoints are more sensitive than the general OAuth flow (NFR / CAT 02).
    AUTH_PASSWORD_RATE_LIMIT = os.getenv("AUTH_PASSWORD_RATE_LIMIT", "5 per minute")
    # Trust N reverse-proxy hops for X-Forwarded-For/-Proto so the rate limiter and
    # OAuth/redirect logic see the real client IP and scheme (0 = don't trust any).
    # Behind the prod Apache/Caddy edge this must be >=1 or every client looks like
    # the proxy IP and per-client limits collapse into one global bucket.
    PROXY_FIX_HOPS = int(os.getenv("PROXY_FIX_HOPS", "0"))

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
    # The test suite exercises the docs/spec endpoints directly, so keep them on
    # regardless of APP_ENV (which defaults to production).
    ENABLE_API_DOCS = True
    # Tests assert the deterministic router + clarifier behavior and must never
    # make live LLM network calls (results would be non-deterministic/flaky).
    LLM_ASSIST_ENABLED = False
    GEMINI_API_KEY = ""
    # V2 context routing is deterministic (no LLM); keep on in tests so the
    # regression matrix exercises the short-circuits by default.
    CONTEXT_AWARE_TOOL_ROUTING_V2 = True
    CONTEXT_ROUTING_SHADOW = False
    CONTEXT_RESULT_SET_TTL_SECONDS = 2 * 60 * 60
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
    # Async queue: default OFF in tests so enqueue_llm runs inline (no Redis/broker
    # needed), exercising the AsyncJob lifecycle deterministically. Tests that want
    # to exercise the Celery task path flip QUEUE_ENABLED=True; the eager flags
    # below then run the task in-process with no broker.
    QUEUE_ENABLED = False
    CELERY_TASK_ALWAYS_EAGER = True
    CELERY_TASK_EAGER_PROPAGATES = True
    # Real in-process client (not a hand-rolled fake) — exercises the actual
    # qdrant-client wire/query code, just with no Docker/network needed.
    QDRANT_URL = ":memory:"
    GOOGLE_TOKEN_ENCRYPTION_KEY = os.getenv("GOOGLE_TOKEN_ENCRYPTION_KEY", "")
    GOOGLE_OAUTH_CLIENT_ID = os.getenv("GOOGLE_OAUTH_CLIENT_ID", "test-client-id")
    GOOGLE_OAUTH_CLIENT_SECRET = os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", "test-secret")
    GOOGLE_OAUTH_REDIRECT_URI = "http://localhost:5000/api/google/oauth/callback"
    SECRET_KEY = "test-secret-key"
    APP_JWT_SECRET = "test-jwt-secret"
