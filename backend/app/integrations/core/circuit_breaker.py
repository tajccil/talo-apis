"""Minimal, reusable circuit breaker.

Introduced for the Microsoft Graph calls (US-E1-API-3); kept generic so the
push service (US-E7-API-1) and other upstream integrations can reuse it rather
than each rolling their own. Not a distributed breaker — per-process state is
sufficient for the pilot.

Pattern: after ``fail_max`` consecutive failures the circuit OPENS and calls
fail fast for ``reset_timeout`` seconds; the next call after that is a half-open
trial that closes the circuit on success or re-opens it on failure.
"""
from __future__ import annotations

import time
from typing import Callable, TypeVar

T = TypeVar("T")


class CircuitOpenError(Exception):
    """Raised when a call is rejected because the circuit is open."""


class CircuitBreaker:
    def __init__(self, fail_max: int = 3, reset_timeout: float = 30.0, name: str = "circuit"):
        self.fail_max = fail_max
        self.reset_timeout = reset_timeout
        self.name = name
        self._failures = 0
        self._opened_at: float | None = None

    @property
    def is_open(self) -> bool:
        return self._opened_at is not None and (time.monotonic() - self._opened_at) < self.reset_timeout

    def reset(self) -> None:
        self._failures = 0
        self._opened_at = None

    def call(self, fn: Callable[..., T], *args, **kwargs) -> T:
        if self.is_open:
            raise CircuitOpenError(f"{self.name} circuit is open; skipping call.")
        # Cooldown elapsed -> allow a half-open trial.
        self._opened_at = None
        try:
            result = fn(*args, **kwargs)
        except Exception:
            self._failures += 1
            if self._failures >= self.fail_max:
                self._opened_at = time.monotonic()
            raise
        self._failures = 0
        return result
