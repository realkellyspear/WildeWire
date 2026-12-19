"""Per-host 3-strike circuit breaker and Retry-After / exponential backoff."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Literal


class CircuitBreakerOpenError(RuntimeError):
    """Raised when a host's circuit breaker is open and blocking outbound requests."""

    def __init__(self, host: str, retry_after_seconds: float) -> None:
        self.host = host
        self.retry_after_seconds = retry_after_seconds
        super().__init__(
            f"Circuit breaker open for {host!r}; retry after {retry_after_seconds:.1f}s"
        )


@dataclass
class _HostState:
    failures: int = 0
    opened_at: float | None = None


class HostCircuitBreaker:
    """Track consecutive failures per host and trip after N strikes."""

    def __init__(
        self,
        *,
        threshold: int = 3,
        cooldown_seconds: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if threshold < 1:
            raise ValueError("threshold must be >= 1")
        if cooldown_seconds <= 0:
            raise ValueError("cooldown_seconds must be > 0")
        self.threshold = threshold
        self.cooldown_seconds = cooldown_seconds
        self._clock = clock
        self._hosts: dict[str, _HostState] = {}

    def state(self, host: str) -> Literal["closed", "open", "half_open"]:
        """Return the current circuit state for a host."""
        entry = self._hosts.get(host)
        if entry is None or entry.opened_at is None:
            return "closed"
        elapsed = self._clock() - entry.opened_at
        if elapsed >= self.cooldown_seconds:
            return "half_open"
        return "open"

    def failure_count(self, host: str) -> int:
        """Return the consecutive failure count recorded for a host."""
        entry = self._hosts.get(host)
        return entry.failures if entry is not None else 0

    def check(self, host: str) -> None:
        """Raise CircuitBreakerOpenError if the host circuit is currently open."""
        entry = self._hosts.get(host)
        if entry is None or entry.opened_at is None:
            return
        elapsed = self._clock() - entry.opened_at
        if elapsed < self.cooldown_seconds:
            remaining = max(0.0, self.cooldown_seconds - elapsed)
            raise CircuitBreakerOpenError(host, remaining)

    def record_success(self, host: str) -> None:
        """Reset failure counters and close the circuit for a host."""
        self._hosts.pop(host, None)

    def record_failure(self, host: str) -> bool:
        """Increment failure count for a host; return True if this call tripped the breaker."""
        entry = self._hosts.setdefault(host, _HostState())
        entry.failures += 1
        if entry.failures >= self.threshold:
            entry.opened_at = self._clock()
            return True
        return False


def compute_backoff_delay(
    attempt: int,
    retry_after_header: str | None = None,
    *,
    base_seconds: float = 30.0,
    now_utc: datetime | None = None,
) -> float:
    """Honor Retry-After verbatim when valid; otherwise compute base * 2**attempt."""
    if retry_after_header is not None:
        raw = retry_after_header.strip()
        if raw:
            try:
                return max(0.0, float(raw))
            except ValueError:
                try:
                    target = parsedate_to_datetime(raw)
                except (TypeError, ValueError):
                    target = None
                if target is not None:
                    if target.tzinfo is None:
                        target = target.replace(tzinfo=timezone.utc)
                    ref = now_utc or datetime.now(timezone.utc)
                    return max(0.0, (target - ref).total_seconds())

    return float(base_seconds * (2**attempt))
