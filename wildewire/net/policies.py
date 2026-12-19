"""Per-host politeness policies, TTLs, and Wikimedia User-Agent validation."""

from __future__ import annotations

import re
from dataclasses import dataclass


class WikimediaUserAgentError(ValueError):
    """Raised when a wikimedia.org request lacks a compliant contact User-Agent."""


@dataclass(frozen=True, slots=True)
class HostPolicy:
    """Rate limit, concurrency, cache TTL, and UA rules for an upstream host."""

    host: str
    max_rate: float
    time_period: float
    max_concurrency: int
    default_ttl_seconds: int
    requires_contact_ua: bool = False


SOURCE_TTLS: dict[str, int] = {
    "trends_rss": 15 * 60,        # 15 minutes
    "wikimedia": 24 * 60 * 60,    # 24 hours
    "autocomplete": 7 * 24 * 3600,  # 7 days
    "hn_algolia": 60 * 60,        # 1 hour
    "byok_serp": 7 * 24 * 3600,   # 7 days
    "byok_volume": 30 * 24 * 3600,  # 30 days
}

HOST_POLICIES: dict[str, HostPolicy] = {
    "suggestqueries.google.com": HostPolicy(
        host="suggestqueries.google.com",
        max_rate=1.5,
        time_period=1.0,
        max_concurrency=2,
        default_ttl_seconds=SOURCE_TTLS["autocomplete"],
    ),
    "api.bing.com": HostPolicy(
        host="api.bing.com",
        max_rate=2.0,
        time_period=1.0,
        max_concurrency=2,
        default_ttl_seconds=SOURCE_TTLS["autocomplete"],
    ),
    "trends.google.com": HostPolicy(
        host="trends.google.com",
        max_rate=1.0,
        time_period=1.0,
        max_concurrency=1,
        default_ttl_seconds=SOURCE_TTLS["trends_rss"],
    ),
    "wikimedia.org": HostPolicy(
        host="wikimedia.org",
        max_rate=1.5,
        time_period=1.0,
        max_concurrency=3,
        default_ttl_seconds=SOURCE_TTLS["wikimedia"],
        requires_contact_ua=True,
    ),
    "hn.algolia.com": HostPolicy(
        host="hn.algolia.com",
        max_rate=2.0,
        time_period=1.0,
        max_concurrency=3,
        default_ttl_seconds=SOURCE_TTLS["hn_algolia"],
    ),
}

_DEFAULT_POLICY = HostPolicy(
    host="default",
    max_rate=1.0,
    time_period=1.0,
    max_concurrency=2,
    default_ttl_seconds=3600,
)

_BANNED_UA_PREFIXES = (
    "python-httpx",
    "python-requests",
    "curl",
    "wget",
    "urllib",
    "aiohttp",
    "mozilla/",
)
_APP_VERSION_RE = re.compile(r"[A-Za-z][A-Za-z0-9._-]*/[0-9][A-Za-z0-9._-]*")
_CONTACT_URL_RE = re.compile(r"https?://\S+")
_CONTACT_EMAIL_RE = re.compile(r"[^@\s<>()]+@[^@\s<>()]+\.[^@\s<>()]+")


def get_host_policy(host: str) -> HostPolicy:
    """Resolve the canonical politeness policy for a hostname."""
    normalized = host.strip().lower()
    if normalized in HOST_POLICIES:
        return HOST_POLICIES[normalized]
    if (
        normalized == "wikimedia.org"
        or normalized.endswith(".wikimedia.org")
        or normalized == "wikipedia.org"
        or normalized.endswith(".wikipedia.org")
    ):
        return HOST_POLICIES["wikimedia.org"]
    return HostPolicy(
        host=normalized or _DEFAULT_POLICY.host,
        max_rate=_DEFAULT_POLICY.max_rate,
        time_period=_DEFAULT_POLICY.time_period,
        max_concurrency=_DEFAULT_POLICY.max_concurrency,
        default_ttl_seconds=_DEFAULT_POLICY.default_ttl_seconds,
    )


def validate_wikimedia_user_agent(ua: str | None) -> str:
    """Validate that a User-Agent satisfies Wikimedia's contact-info policy."""
    if ua is None or not ua.strip():
        raise WikimediaUserAgentError(
            "Wikimedia requests require WILDEWIRE_WIKIMEDIA_USER_AGENT with app name, "
            "version, and contact email/URL (e.g. 'WildeWire/0.1.0 (mailto:you@example.com)')."
        )

    cleaned = ua.strip()
    lowered = cleaned.lower()
    if any(lowered.startswith(prefix) for prefix in _BANNED_UA_PREFIXES):
        raise WikimediaUserAgentError(
            f"Generic User-Agent {cleaned!r} is rejected by Wikimedia; supply a custom "
            "AppName/Version and contact URL or email."
        )

    if not _APP_VERSION_RE.search(cleaned):
        raise WikimediaUserAgentError(
            f"Wikimedia User-Agent {cleaned!r} must include an AppName/Version token "
            "(e.g. 'WildeWire/0.1.0')."
        )

    if not (_CONTACT_URL_RE.search(cleaned) or _CONTACT_EMAIL_RE.search(cleaned)):
        raise WikimediaUserAgentError(
            f"Wikimedia User-Agent {cleaned!r} must include a contact URL or email address."
        )

    return cleaned
