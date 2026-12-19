"""Polite HTTP client, per-host rate limits, SQLite cache, and circuit breakers."""

from wildewire.net.cache import CachedResponse, SqliteHttpCache, make_cache_key
from wildewire.net.circuit_breaker import (
    CircuitBreakerOpenError,
    HostCircuitBreaker,
    compute_backoff_delay,
)
from wildewire.net.client import PoliteHttpClient, PoliteHttpError, PoliteResponse
from wildewire.net.policies import (
    HOST_POLICIES,
    SOURCE_TTLS,
    HostPolicy,
    WikimediaUserAgentError,
    get_host_policy,
    validate_wikimedia_user_agent,
)

__all__ = [
    "CachedResponse",
    "CircuitBreakerOpenError",
    "HOST_POLICIES",
    "HostCircuitBreaker",
    "HostPolicy",
    "PoliteHttpClient",
    "PoliteHttpError",
    "PoliteResponse",
    "SOURCE_TTLS",
    "SqliteHttpCache",
    "WikimediaUserAgentError",
    "compute_backoff_delay",
    "get_host_policy",
    "make_cache_key",
    "validate_wikimedia_user_agent",
]
