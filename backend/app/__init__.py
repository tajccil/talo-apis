"""Flask application factory."""
from __future__ import annotations

from flask import Flask, jsonify

from app.config import Config
from app.extensions import cors, db, limiter, vector_store
from app.integrations.core.permission_policy import IntegrationError


def create_app(config_object=Config) -> Flask:
    app = Flask(__name__)
    app.config.from_object(config_object)

    # Behind the edge proxy (Apache/Caddy), trust X-Forwarded-For/-Proto for the
    # configured number of hops so the rate limiter keys on the REAL client IP
    # (not the proxy's single IP, which would collapse every client into one
    # bucket) and OAuth/redirect logic sees the correct https scheme. Off (0) by
    # default for direct/local runs; set PROXY_FIX_HOPS=1 behind one proxy.
    hops = int(app.config.get("PROXY_FIX_HOPS", 0) or 0)
    if hops > 0:
        from werkzeug.middleware.proxy_fix import ProxyFix

        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=hops, x_proto=hops, x_host=hops)

    # Extensions
    db.init_app(app)
    cors.init_app(
        app,
        resources={r"/api/*": {"origins": app.config["ALLOWED_ORIGINS"]}},
        supports_credentials=True,
    )
    limiter.init_app(app)
    vector_store.init_app(app)

    # Sync the Celery instance with this app's config (broker/backend + eager mode
    # for tests). Imported lazily to avoid an import cycle through app.tasks.
    from app.tasks.celery_app import init_celery

    init_celery(app)

    _register_blueprints(app)
    _register_health(app)
    _register_error_handlers(app)

    return app


def _register_blueprints(app: Flask) -> None:
    from app.api.activity import activity_bp
    from app.api.audit import audit_bp
    from app.api.automation import automation_bp
    from app.api.billing import billing_bp
    from app.api.brief import brief_bp
    from app.api.calendar import calendar_bp
    from app.api.chat import chat_bp
    from app.api.connections import connections_bp
    from app.api.family_members import family_members_bp
    from app.api.jobs import jobs_bp
    from app.api.location import location_bp
    from app.api.maps import maps_bp
    from app.api.memory import memory_bp
    from app.api.profile import profile_bp
    from app.api.push import push_bp
    from app.api.suggestions import suggestions_bp
    from app.api.term_dates import term_dates_bp
    from app.api.voice import voice_bp
    from app.api.weather import weather_bp
    from app.auth.routes import auth_bp, google_oauth_bp, microsoft_oauth_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(google_oauth_bp)
    app.register_blueprint(microsoft_oauth_bp)
    app.register_blueprint(connections_bp)
    app.register_blueprint(location_bp)
    app.register_blueprint(maps_bp)
    app.register_blueprint(automation_bp)
    app.register_blueprint(audit_bp)
    app.register_blueprint(activity_bp)
    app.register_blueprint(chat_bp)
    app.register_blueprint(calendar_bp)
    app.register_blueprint(brief_bp)
    app.register_blueprint(memory_bp)
    app.register_blueprint(jobs_bp)
    app.register_blueprint(profile_bp)
    app.register_blueprint(family_members_bp)
    app.register_blueprint(weather_bp)
    app.register_blueprint(suggestions_bp)
    app.register_blueprint(term_dates_bp)
    app.register_blueprint(voice_bp)
    app.register_blueprint(push_bp)
    app.register_blueprint(billing_bp)

    if app.config.get("ENABLE_API_DOCS"):
        from app.api.docs import docs_bp

        app.register_blueprint(docs_bp)

    if app.config.get("ENABLE_DEV_LOGIN_PAGE"):
        from app.api.dev import dev_bp

        app.register_blueprint(dev_bp)


def _register_health(app: Flask) -> None:
    @app.get("/api/health")
    def health():
        required = {
            "GOOGLE_OAUTH_CLIENT_ID": app.config.get("GOOGLE_OAUTH_CLIENT_ID"),
            "GOOGLE_OAUTH_CLIENT_SECRET": app.config.get("GOOGLE_OAUTH_CLIENT_SECRET"),
            "GOOGLE_OAUTH_REDIRECT_URI": app.config.get("GOOGLE_OAUTH_REDIRECT_URI"),
            "GOOGLE_TOKEN_ENCRYPTION_KEY": app.config.get("GOOGLE_TOKEN_ENCRYPTION_KEY"),
        }
        return jsonify({
            "status": "ok",
            "app": app.config.get("GOOGLE_APP_NAME"),
            "automation_enabled": app.config.get("GOOGLE_AUTOMATION_ENABLED"),
            "mcp_enabled": app.config.get("GOOGLE_MCP_ENABLED"),
            "maps_configured": bool(app.config.get("GOOGLE_MAPS_API_KEY")),
            "llm_assist": bool(app.config.get("LLM_ASSIST_ENABLED") and app.config.get("GEMINI_API_KEY")),
            "vector_store_connected": vector_store.healthy(),
            "missing_config": [k for k, v in required.items() if not v],
        })


def _register_error_handlers(app: Flask) -> None:
    @app.errorhandler(IntegrationError)
    def handle_integration_error(err: IntegrationError):
        return jsonify(err.to_dict()), err.status_code

    @app.errorhandler(Exception)
    def handle_http_exception(err):
        from werkzeug.exceptions import HTTPException
        if isinstance(err, HTTPException):
            return (
                jsonify({"error": (err.name or "error").lower().replace(" ", "_"), "message": err.description}),
                err.code or 500,
            )
        if not app.config.get("TESTING"):
            app.logger.exception("Unhandled error: %s", err)
            return jsonify({"error": "internal_error", "message": "An unexpected error occurred."}), 500
        raise err
