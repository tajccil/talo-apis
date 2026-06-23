"""WSGI entry point. Run with gunicorn `wsgi:app` or `flask --app wsgi run`."""
from __future__ import annotations

from app import create_app

app = create_app()


@app.cli.command("gen-key")
def gen_key():
    """Print a fresh Fernet key for GOOGLE_TOKEN_ENCRYPTION_KEY."""
    from app.integrations.core.crypto import generate_key

    print(generate_key())


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)
