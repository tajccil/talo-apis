"""Password auth logic (US-E1-API-1): hashing, breach check, lockout, reset.

Kept free of route/request concerns (mirrors the ``*_service.py`` split used
elsewhere) so it's unit-testable and reusable. CAT 02: Argon2id hashing, HIBP
breach rejection, and brute-force lockout live here.
"""
from __future__ import annotations

import hashlib
import secrets
import smtplib
from datetime import timedelta, timezone
from email.message import EmailMessage

import requests
from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error
from flask import current_app

from app.models.types import utcnow

# Argon2id is the argon2-cffi default (type=ID). One shared hasher instance.
_hasher = PasswordHasher()

MIN_PASSWORD_LENGTH = 12

# Brute-force lockout: N failures inside WINDOW -> locked for DURATION.
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_WINDOW = timedelta(minutes=15)
LOCKOUT_DURATION = timedelta(minutes=15)

# Password reset token lifetime.
RESET_TOKEN_TTL = timedelta(minutes=30)

_HIBP_RANGE_URL = "https://api.pwnedpasswords.com/range/{prefix}"


def _as_aware(dt):
    """Normalize a (possibly naive) stored datetime to tz-aware UTC.

    ``utcnow()`` is tz-aware, but MongoEngine returns naive UTC datetimes on
    reload — comparing the two directly raises. Stored values are UTC, so we
    just attach the tz before comparing.
    """
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# --- hashing --------------------------------------------------------------
def hash_password(raw: str) -> str:
    return _hasher.hash(raw)


def verify_password(password_hash: str | None, raw: str) -> bool:
    if not password_hash:
        return False
    try:
        return _hasher.verify(password_hash, raw)
    except Argon2Error:
        return False


def password_too_short(raw: str) -> bool:
    return len(raw or "") < MIN_PASSWORD_LENGTH


# --- breach check (HIBP k-anonymity) --------------------------------------
def is_password_breached(raw: str) -> bool:
    """True if ``raw`` appears in the HIBP corpus (SHA-1 k-anonymity range API).

    Fail-open: a HIBP outage must never block signup, so any error -> False
    (allow). Disabled entirely when ``PASSWORD_BREACH_CHECK_ENABLED`` is false
    (default in tests) to keep the suite offline and deterministic.
    """
    if not current_app.config.get("PASSWORD_BREACH_CHECK_ENABLED", True):
        return False
    try:
        digest = hashlib.sha1(raw.encode("utf-8")).hexdigest().upper()
        prefix, suffix = digest[:5], digest[5:]
        resp = requests.get(_HIBP_RANGE_URL.format(prefix=prefix), timeout=10)
        resp.raise_for_status()
        for line in resp.text.splitlines():
            candidate, _, _count = line.partition(":")
            if candidate.strip().upper() == suffix:
                return True
        return False
    except Exception:  # noqa: BLE001 — fail-open on any HIBP/network error
        current_app.logger.warning("HIBP breach check failed; allowing password (fail-open).")
        return False


# --- brute-force lockout --------------------------------------------------
def is_locked(user) -> bool:
    locked_until = _as_aware(user.locked_until)
    return bool(locked_until and locked_until > utcnow())


def register_failed_login(user) -> None:
    """Record one failed attempt; lock the account once the threshold is hit."""
    now = utcnow()
    # Reset the counter if the previous failure was outside the sliding window.
    last_failed = _as_aware(user.last_failed_login_at)
    if last_failed and (now - last_failed) > LOCKOUT_WINDOW:
        user.failed_login_attempts = 0
    user.failed_login_attempts = (user.failed_login_attempts or 0) + 1
    user.last_failed_login_at = now
    if user.failed_login_attempts >= MAX_FAILED_ATTEMPTS:
        user.locked_until = now + LOCKOUT_DURATION
    user.save()


def reset_lockout(user) -> None:
    """Clear failure state after a successful login."""
    user.failed_login_attempts = 0
    user.last_failed_login_at = None
    user.locked_until = None
    user.save()


# --- password reset tokens ------------------------------------------------
def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def create_reset_token(user) -> str:
    """Issue a single-use reset token; store only its hash + expiry. Returns raw token."""
    raw_token = secrets.token_urlsafe(32)
    user.password_reset_token_hash = _hash_token(raw_token)
    user.password_reset_expires_at = utcnow() + RESET_TOKEN_TTL
    user.save()
    return raw_token


def consume_reset_token(raw_token: str):
    """Return the user for a valid, unexpired token and invalidate it; else None."""
    from app.models import User

    if not raw_token:
        return None
    user = User.objects(password_reset_token_hash=_hash_token(raw_token)).first()
    if user is None:
        return None
    expires_at = _as_aware(user.password_reset_expires_at)
    if not expires_at or expires_at < utcnow():
        return None
    # Single-use: clear the token so it can't be replayed.
    user.password_reset_token_hash = None
    user.password_reset_expires_at = None
    user.save()
    return user


def send_password_reset_email(user, reset_link: str) -> None:
    """Email the reset link over SMTP; falls back to logging it when no SMTP
    relay is configured (local dev) so the flow stays usable without setup.

    Fail-open like the HIBP check: a broken/unreachable SMTP relay must never
    surface as an error to the caller (forgot-password always returns 200 to
    avoid user enumeration) -- log the link as a fallback instead.
    """
    host = current_app.config.get("SMTP_HOST")
    if not host:
        current_app.logger.info("Password reset link for %s: %s", user.email, reset_link)
        return

    message = EmailMessage()
    message["Subject"] = "Reset your TALO password"
    message["From"] = current_app.config["SMTP_FROM_EMAIL"]
    message["To"] = user.email
    message.set_content(
        "We received a request to reset your TALO password.\n\n"
        f"Reset it here (expires in 30 minutes): {reset_link}\n\n"
        "If you didn't request this, you can safely ignore this email."
    )

    try:
        with smtplib.SMTP(host, current_app.config["SMTP_PORT"], timeout=10) as smtp:
            if current_app.config.get("SMTP_USE_TLS", True):
                smtp.starttls()
            username = current_app.config.get("SMTP_USERNAME")
            password = current_app.config.get("SMTP_PASSWORD")
            if username and password:
                smtp.login(username, password)
            smtp.send_message(message)
    except (smtplib.SMTPException, OSError):
        current_app.logger.exception("Failed to send password reset email to %s", user.email)
        current_app.logger.info("Password reset link for %s: %s", user.email, reset_link)
