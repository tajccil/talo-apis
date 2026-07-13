"""Flask extension singletons, initialized in the app factory."""
from __future__ import annotations

import mongoengine
from flask_cors import CORS
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

from app.integrations.vector.qdrant_client import vector_store


class _MongoEngine:
    """Thin Flask extension that connects MongoEngine on app init."""

    def init_app(self, app) -> None:
        settings = app.config.get("MONGODB_SETTINGS", {}).copy()
        use_mock = settings.pop("_use_mock", False)
        host = settings.pop("host", "mongodb://localhost:27017/automation_hub")
        db_name = settings.pop("db", None)
        mongoengine.disconnect_all()
        if use_mock:
            import mongomock
            mongoengine.connect(
                host=host, db=db_name, mongo_client_class=mongomock.MongoClient, **settings
            )
        else:
            mongoengine.connect(host=host, db=db_name, **settings)


db = _MongoEngine()
cors = CORS()
limiter = Limiter(key_func=get_remote_address, default_limits=[])
