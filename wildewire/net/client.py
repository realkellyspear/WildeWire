"""Polite async HTTP client enforcing rate limits, concurrency caps, TTL cache, and circuit breakers."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx
from aiolimiter import AsyncLimiter

from wildewire.config import WildeWireSettings
from wildewire.net.cache import SqliteHttpCache, make_cache_key
from wildewire.net.circuit_breaker import (
    CircuitBreakerOpenError,
    HostCircuitBreaker,
    compute_backoff_delay,
)
from wildewire.net.policies import (
    SOURCE_TTLS,
    HostPolicy,
    get_host_policy,
    validate_wikimedia_user_agent,
)
from wildewire.storage.db import RadarDB


class PoliteHttpError(RuntimeError):
    """Raised when an upstream request fails after exhausting retries."""

    def __init__(
        self,
        message: str,
        *,
        host: str,
        status_code: int | None = None,
    ) -> None:
        self.host = host
        self.status_code = status_code
        super().__init__(message)


@dataclass(slots=True)
class PoliteResponse:
    """Normalized HTTP response returned by PoliteHttpClient."""

    status_code: int
    content: bytes
    content_type: str | None
    url: str
    from_cache: bool
    headers: dict[str, str] = field(default_factory=dict)

    def text(self, encoding: str | None = None) -> str:
        """Decode body bytes using explicit encoding, Content-Type charset, or UTF-8/Latin-1 fallback."""
        if encoding is not None:
            return self.content.decode(encoding)
        if self.content_type:
            for part in self.content_type.split(";"):
                part = part.strip()
                if part.lower().startswith("charset="):
                    charset = part.split("=", 1)[1].strip().strip('"').strip("'")
                    if charset:
                        try:
                            return self.content.decode(charset)
                        except (LookupError, UnicodeDecodeError):
                            break
        try:
            return self.content.decode("utf-8")
        except UnicodeDecodeError:
            return self.content.decode("latin-1")

    def json(self) -> Any:
        """Parse response body as JSON."""
        return json.loads(self.text())


def _is_valid_json_bytes(content: bytes, content_type: str | None) -> bool:
    if not content.strip():
        return False
    resp = PoliteResponse(
        status_code=200,
        content=content,
        content_type=content_type,
        url="",
        from_cache=False,
    )
    try:
        resp.json()
        return True
    except (ValueError, UnicodeDecodeError):
        return False


class PoliteHttpClient:
    """Async HTTP middleware wrapping httpx.AsyncClient with politeness invariants."""

    def __init__(
        self,
        db: RadarDB,
        settings: WildeWireSettings | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.time,
        monotonic_clock: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.db = db
        self.settings = settings or WildeWireSettings()
        self.cache = SqliteHttpCache(db, clock=clock)
        self.breaker = HostCircuitBreaker(
            threshold=self.settings.circuit_breaker_threshold,
            cooldown_seconds=self.settings.circuit_breaker_cooldown_seconds,
            clock=monotonic_clock,
        )
        self._sleep = sleep_fn
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._limiters: dict[str, AsyncLimiter] = {}
        self._semaphores: dict[str, asyncio.Semaphore] = {}

    async def __aenter__(self) -> PoliteHttpClient:
        await self.open()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()

    async def open(self) -> None:
        """Initialize the underlying httpx.AsyncClient."""
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self.settings.http_timeout_seconds,
                transport=self._transport,
                follow_redirects=True,
            )

    async def close(self) -> None:
        """Close the underlying httpx.AsyncClient."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    @property
    def client(self) -> httpx.AsyncClient:
        """Return the open httpx.AsyncClient or raise if not opened."""
        if self._client is None:
            raise RuntimeError(
                "PoliteHttpClient is not open. Use 'async with PoliteHttpClient(...)' or call open()."
            )
        return self._client

    def _get_host_controls(
        self, policy: HostPolicy
    ) -> tuple[AsyncLimiter, asyncio.Semaphore]:
        limiter = self._limiters.get(policy.host)
        if limiter is None:
            limiter = AsyncLimiter(
                max_rate=policy.max_rate,
                time_period=policy.time_period,
            )
            self._limiters[policy.host] = limiter

        sem = self._semaphores.get(policy.host)
        if sem is None:
            sem = asyncio.Semaphore(policy.max_concurrency)
            self._semaphores[policy.host] = sem

        return limiter, sem

    def _build_headers(
        self, policy: HostPolicy, headers: Mapping[str, str] | None
    ) -> dict[str, str]:
        merged = dict(headers or {})
        ua_key = next(
            (k for k in merged if k.lower() == "user-agent"),
            None,
        )
        if ua_key is not None:
            ua: str | None = merged[ua_key]
        elif policy.requires_contact_ua:
            ua = self.settings.wikimedia_user_agent
        else:
            ua = self.settings.default_user_agent

        if policy.requires_contact_ua:
            validated = validate_wikimedia_user_agent(ua)
            merged[ua_key or "User-Agent"] = validated
        elif ua is not None:
            merged[ua_key or "User-Agent"] = ua

        return merged

    async def get(
        self,
        url: str,
        *,
        source_type: str,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        ttl_seconds: int | None = None,
        bypass_cache: bool = False,
        expect_json: bool = False,
        max_retries: int | None = None,
    ) -> PoliteResponse:
        """Execute a cached, rate-limited, circuit-broken HTTP GET request."""
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        if not host:
            raise ValueError(f"URL missing hostname: {url!r}")

        policy = get_host_policy(host)
        bucket_host = policy.host
        request_headers = self._build_headers(policy, headers)

        cache_key = make_cache_key("GET", url, params)
        if not bypass_cache:
            cached = await self.cache.get(cache_key)
            if cached is not None:
                return PoliteResponse(
                    status_code=cached.status_code,
                    content=cached.body,
                    content_type=cached.content_type,
                    url=url,
                    from_cache=True,
                )

        self.breaker.check(bucket_host)
        limiter, sem = self._get_host_controls(policy)

        attempts = (
            max_retries
            if max_retries is not None
            else self.settings.circuit_breaker_threshold
        )
        attempts = max(1, attempts)
        resolved_ttl = (
            ttl_seconds
            if ttl_seconds is not None
            else SOURCE_TTLS.get(source_type, policy.default_ttl_seconds)
        )

        last_error: str = "request failed"
        last_status: int | None = None

        for attempt in range(attempts):
            retry_after: str | None = None
            try:
                async with sem:
                    async with limiter:
                        resp = await self.client.get(
                            url,
                            params=params,
                            headers=request_headers,
                        )
            except httpx.TransportError as exc:
                last_error = f"transport error: {exc}"
                last_status = None
                tripped = self.breaker.record_failure(bucket_host)
                if tripped:
                    raise CircuitBreakerOpenError(
                        bucket_host, self.breaker.cooldown_seconds
                    ) from exc
                if attempt == attempts - 1:
                    raise PoliteHttpError(
                        f"GET {url} failed after {attempts} attempt(s): {last_error}",
                        host=bucket_host,
                        status_code=None,
                    ) from exc
                delay = compute_backoff_delay(
                    attempt,
                    None,
                    base_seconds=self.settings.backoff_base_seconds,
                )
                await self._sleep(delay)
                continue

            content_type = resp.headers.get("content-type")
            last_status = resp.status_code

            if resp.status_code in (429, 503) or 500 <= resp.status_code < 600:
                retry_after = resp.headers.get("retry-after")
                last_error = f"HTTP {resp.status_code}"
                is_failure = True
            elif resp.status_code == 200 and not resp.content.strip():
                last_error = "empty HTTP 200 response body"
                is_failure = True
            elif (
                resp.status_code == 200
                and expect_json
                and not _is_valid_json_bytes(resp.content, content_type)
            ):
                last_error = "malformed or non-JSON HTTP 200 body"
                is_failure = True
            else:
                is_failure = False

            if is_failure:
                tripped = self.breaker.record_failure(bucket_host)
                if tripped:
                    raise CircuitBreakerOpenError(
                        bucket_host, self.breaker.cooldown_seconds
                    )
                if attempt == attempts - 1:
                    raise PoliteHttpError(
                        f"GET {url} failed after {attempts} attempt(s): {last_error}",
                        host=bucket_host,
                        status_code=last_status,
                    )
                delay = compute_backoff_delay(
                    attempt,
                    retry_after,
                    base_seconds=self.settings.backoff_base_seconds,
                )
                await self._sleep(delay)
                continue

            if resp.status_code == 200:
                self.breaker.record_success(bucket_host)
                await self.cache.put(
                    cache_key,
                    host=bucket_host,
                    source_type=source_type,
                    url=str(resp.url),
                    status_code=resp.status_code,
                    body=resp.content,
                    ttl_seconds=resolved_ttl,
                    content_type=content_type,
                    etag=resp.headers.get("etag"),
                    last_modified=resp.headers.get("last-modified"),
                )

            return PoliteResponse(
                status_code=resp.status_code,
                content=resp.content,
                content_type=content_type,
                url=str(resp.url),
                from_cache=False,
                headers=dict(resp.headers),
            )

        raise PoliteHttpError(
            f"GET {url} failed: {last_error}",
            host=bucket_host,
            status_code=last_status,
        )
