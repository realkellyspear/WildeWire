"""Tests for PoliteHttpClient: Wikimedia UA, SQLite TTL cache, backoff, breaker, and semaphore."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import httpx
import pytest

from wildewire.config import WildeWireSettings
from wildewire.net.circuit_breaker import CircuitBreakerOpenError
from wildewire.net.client import PoliteHttpClient, PoliteHttpError
from wildewire.net.policies import SOURCE_TTLS, WikimediaUserAgentError
from wildewire.storage.db import RadarDB


def _make_transport(
    handler: Callable[[httpx.Request], httpx.Response | asyncio.Future[httpx.Response]]
) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


async def test_wikimedia_requires_compliant_contact_user_agent(radar_db: RadarDB) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"items": [{"views": 42}]})

    url = "https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user/Python/daily/20261201/20261202"

    # Missing UA
    async with PoliteHttpClient(
        radar_db,
        WildeWireSettings(wikimedia_user_agent=None),
        transport=_make_transport(handler),
    ) as client:
        with pytest.raises(WikimediaUserAgentError):
            await client.get(url, source_type="wikimedia")
    assert calls == 0

    # Generic / banned UA
    async with PoliteHttpClient(
        radar_db,
        WildeWireSettings(wikimedia_user_agent="python-httpx/0.28.1"),
        transport=_make_transport(handler),
    ) as client:
        with pytest.raises(WikimediaUserAgentError):
            await client.get(url, source_type="wikimedia")
    assert calls == 0

    # App/version without contact info
    async with PoliteHttpClient(
        radar_db,
        WildeWireSettings(wikimedia_user_agent="WildeWire/0.1.0"),
        transport=_make_transport(handler),
    ) as client:
        with pytest.raises(WikimediaUserAgentError):
            await client.get(url, source_type="wikimedia")
    assert calls == 0

    # Compliant contact UA works for both wikimedia.org and *.wikipedia.org
    async with PoliteHttpClient(
        radar_db,
        WildeWireSettings(
            wikimedia_user_agent="WildeWire/0.1.0 (mailto:editor@example.org)"
        ),
        transport=_make_transport(handler),
    ) as client:
        resp1 = await client.get(url, source_type="wikimedia", expect_json=True)
        resp2 = await client.get(
            "https://en.wikipedia.org/w/rest.php/v1/search/page",
            params={"q": "sqlite"},
            source_type="wikimedia",
            expect_json=True,
        )
    assert resp1.from_cache is False
    assert resp2.from_cache is False
    assert calls == 2


async def test_sqlite_cache_ignores_upstream_no_cache_and_honors_source_ttls(
    radar_db: RadarDB,
) -> None:
    now = 1_700_000_000.0
    calls = 0

    def clock() -> float:
        return now

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json=["seed", [f"suggestion {calls}"]],
            headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
        )

    async with PoliteHttpClient(
        radar_db,
        WildeWireSettings(),
        transport=_make_transport(handler),
        clock=clock,
    ) as client:
        url = "https://suggestqueries.google.com/complete/search"
        first = await client.get(
            url,
            params={"client": "chrome", "q": "notion"},
            source_type="autocomplete",
            expect_json=True,
        )
        assert first.from_cache is False
        assert calls == 1

        # Within 7d TTL -> served from cache despite upstream Cache-Control: no-store
        now += 6 * 24 * 3600
        second = await client.get(
            url,
            params={"q": "notion", "client": "chrome"},
            source_type="autocomplete",
            expect_json=True,
        )
        assert second.from_cache is True
        assert second.json() == first.json()
        assert calls == 1

        # Past 7d TTL -> re-fetched
        now += 2 * 24 * 3600
        third = await client.get(
            url,
            params={"client": "chrome", "q": "notion"},
            source_type="autocomplete",
            expect_json=True,
        )
        assert third.from_cache is False
        assert calls == 2

        # Trends RSS TTL = 15 minutes
        trends_url = "https://trends.google.com/trending/rss"
        t1 = await client.get(trends_url, params={"geo": "US"}, source_type="trends_rss")
        assert t1.from_cache is False
        assert calls == 3
        now += SOURCE_TTLS["trends_rss"] + 1
        t2 = await client.get(trends_url, params={"geo": "US"}, source_type="trends_rss")
        assert t2.from_cache is False
        assert calls == 4


async def test_retry_after_and_exponential_backoff_recovery(radar_db: RadarDB) -> None:
    sleeps: list[float] = []
    attempt = 0

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempt
        attempt += 1
        if attempt == 1:
            return httpx.Response(429, headers={"Retry-After": "12"})
        if attempt in (2, 3, 4):
            return httpx.Response(503)
        return httpx.Response(200, json={"hits": []})

    settings = WildeWireSettings(
        backoff_base_seconds=30.0,
        circuit_breaker_threshold=5,
    )
    async with PoliteHttpClient(
        radar_db,
        settings,
        transport=_make_transport(handler),
        sleep_fn=fake_sleep,
    ) as client:
        resp = await client.get(
            "https://hn.algolia.com/api/v1/search",
            params={"query": "sqlite"},
            source_type="hn_algolia",
            expect_json=True,
            max_retries=5,
        )

    assert resp.status_code == 200
    assert attempt == 5
    # Attempt 0 honored Retry-After=12; attempts 1..3 used 30*2^1=60, 30*2^2=120, 30*2^3=240
    assert sleeps == [12.0, 60.0, 120.0, 240.0]


async def test_exponential_backoff_sequence_30_60_120(radar_db: RadarDB) -> None:
    sleeps: list[float] = []
    attempt = 0

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempt
        attempt += 1
        if attempt <= 3:
            return httpx.Response(429)
        return httpx.Response(200, json={"ok": True})

    settings = WildeWireSettings(
        backoff_base_seconds=30.0,
        circuit_breaker_threshold=4,
    )
    async with PoliteHttpClient(
        radar_db,
        settings,
        transport=_make_transport(handler),
        sleep_fn=fake_sleep,
    ) as client:
        resp = await client.get(
            "https://api.bing.com/qsonhs.aspx",
            params={"q": "sqlite", "mkt": "en-US"},
            source_type="autocomplete",
            expect_json=True,
            max_retries=4,
        )

    assert resp.status_code == 200
    assert sleeps == [30.0, 60.0, 120.0]


async def test_three_strike_circuit_breaker_isolation_and_recovery(
    radar_db: RadarDB,
) -> None:
    mono_now = 100.0
    bing_calls = 0
    hn_calls = 0

    def mono_clock() -> float:
        return mono_now

    async def fake_sleep(seconds: float) -> None:
        return None

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal bing_calls, hn_calls
        if request.url.host == "api.bing.com":
            bing_calls += 1
            if bing_calls <= 3:
                # Simulate soft-block HTML CAPTCHA page on HTTP 200
                return httpx.Response(200, text="<html><body>blocked</body></html>")
            return httpx.Response(200, json={"AS": {"Results": []}})

        hn_calls += 1
        if request.url.path.endswith("/missing"):
            return httpx.Response(404, json={"error": "not found"})
        return httpx.Response(200, json={"hits": [{"objectID": "1"}]})

    settings = WildeWireSettings(
        circuit_breaker_threshold=3,
        circuit_breaker_cooldown_seconds=300.0,
    )
    async with PoliteHttpClient(
        radar_db,
        settings,
        transport=_make_transport(handler),
        monotonic_clock=mono_clock,
        sleep_fn=fake_sleep,
    ) as client:
        bing_url = "https://api.bing.com/qsonhs.aspx"
        # Two strikes raise PoliteHttpError; third strike trips CircuitBreakerOpenError
        for _ in range(2):
            with pytest.raises(PoliteHttpError):
                await client.get(
                    bing_url,
                    source_type="autocomplete",
                    expect_json=True,
                    max_retries=1,
                )

        with pytest.raises(CircuitBreakerOpenError) as exc_info:
            await client.get(
                bing_url,
                source_type="autocomplete",
                expect_json=True,
                max_retries=1,
            )
        assert exc_info.value.host == "api.bing.com"
        assert bing_calls == 3

        # 4th call while open is short-circuited with zero transport hits
        with pytest.raises(CircuitBreakerOpenError):
            await client.get(
                bing_url,
                source_type="autocomplete",
                expect_json=True,
                max_retries=1,
            )
        assert bing_calls == 3

        # Other hosts remain unaffected; HTTP 404 does not trip breaker
        hn_404 = await client.get(
            "https://hn.algolia.com/api/v1/missing",
            source_type="hn_algolia",
            max_retries=1,
        )
        assert hn_404.status_code == 404
        assert client.breaker.state("hn.algolia.com") == "closed"

        hn_ok = await client.get(
            "https://hn.algolia.com/api/v1/search",
            source_type="hn_algolia",
            expect_json=True,
        )
        assert hn_ok.status_code == 200
        assert hn_calls == 2

        # Advance past cooldown -> half-open probe succeeds and closes circuit
        mono_now += 301.0
        assert client.breaker.state("api.bing.com") == "half_open"
        recovered = await client.get(
            bing_url,
            source_type="autocomplete",
            expect_json=True,
        )
        assert recovered.status_code == 200
        assert bing_calls == 4
        assert client.breaker.state("api.bing.com") == "closed"


async def test_per_host_concurrency_semaphore_cap(radar_db: RadarDB) -> None:
    active = 0
    max_observed = 0

    async def async_handler(request: httpx.Request) -> httpx.Response:
        nonlocal active, max_observed
        active += 1
        max_observed = max(max_observed, active)
        await asyncio.sleep(0.05)
        active -= 1
        return httpx.Response(200, json=[request.url.params.get("q"), []])

    transport = httpx.MockTransport(async_handler)
    async with PoliteHttpClient(radar_db, WildeWireSettings(), transport=transport) as client:
        # Relax rate limiter for this test so concurrency cap (max_concurrency=2) is the tight constraint
        from aiolimiter import AsyncLimiter

        client._limiters["suggestqueries.google.com"] = AsyncLimiter(100, 1.0)
        tasks = [
            client.get(
                "https://suggestqueries.google.com/complete/search",
                params={"client": "chrome", "q": f"seed-{i}"},
                source_type="autocomplete",
                expect_json=True,
            )
            for i in range(6)
        ]
        results = await asyncio.gather(*tasks)

    assert len(results) == 6
    assert max_observed == 2
