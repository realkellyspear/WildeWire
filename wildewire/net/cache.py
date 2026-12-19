"""Persistent SQLite HTTP response cache backed by radar.db's http_cache table."""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from wildewire.storage.db import RadarDB


@dataclass(frozen=True, slots=True)
class CachedResponse:
    """Cached HTTP payload stored in SQLite."""

    status_code: int
    content_type: str | None
    body: bytes
    etag: str | None
    last_modified: str | None
    fetched_at: int
    expires_at: int


def make_cache_key(
    method: str, url: str, params: Mapping[str, Any] | None = None
) -> str:
    """Build a deterministic SHA-256 cache key from method, URL, and sorted query params."""
    parts = urlsplit(url)
    merged_params: list[tuple[str, str]] = parse_qsl(
        parts.query, keep_blank_values=True
    )
    if params:
        for key, value in params.items():
            if value is None:
                continue
            if isinstance(value, (list, tuple)):
                for item in value:
                    merged_params.append((str(key), str(item)))
            else:
                merged_params.append((str(key), str(value)))

    merged_params.sort(key=lambda pair: (pair[0], pair[1]))
    canonical_query = urlencode(merged_params, doseq=True)
    canonical_url = urlunsplit(
        (
            parts.scheme.lower(),
            parts.netloc.lower(),
            parts.path,
            canonical_query,
            "",
        )
    )
    raw = f"{method.upper()} {canonical_url}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class SqliteHttpCache:
    """Read/write source-TTL HTTP cache inside RadarDB."""

    def __init__(
        self,
        db: RadarDB,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.db = db
        self._clock = clock

    async def get(self, cache_key: str) -> CachedResponse | None:
        """Return a fresh cached response or None if missing/expired."""
        now = int(self._clock())
        async with self.db.conn.execute(
            """
            SELECT status_code, content_type, body, etag, last_modified, fetched_at, expires_at
              FROM http_cache
             WHERE cache_key = ? AND expires_at > ?
            """,
            (cache_key, now),
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            return None
        return CachedResponse(
            status_code=int(row["status_code"]),
            content_type=row["content_type"],
            body=bytes(row["body"]),
            etag=row["etag"],
            last_modified=row["last_modified"],
            fetched_at=int(row["fetched_at"]),
            expires_at=int(row["expires_at"]),
        )

    async def put(
        self,
        cache_key: str,
        *,
        host: str,
        source_type: str,
        url: str,
        status_code: int,
        body: bytes,
        ttl_seconds: int,
        content_type: str | None = None,
        etag: str | None = None,
        last_modified: str | None = None,
    ) -> None:
        """Persist a response in http_cache with an explicit source TTL."""
        now = int(self._clock())
        expires_at = now + max(0, int(ttl_seconds))
        await self.db.conn.execute(
            """
            INSERT INTO http_cache (
                cache_key,
                host,
                source_type,
                url,
                status_code,
                content_type,
                etag,
                last_modified,
                body,
                fetched_at,
                expires_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(cache_key) DO UPDATE SET
                status_code   = excluded.status_code,
                content_type  = excluded.content_type,
                etag          = excluded.etag,
                last_modified = excluded.last_modified,
                body          = excluded.body,
                fetched_at    = excluded.fetched_at,
                expires_at    = excluded.expires_at
            """,
            (
                cache_key,
                host,
                source_type,
                url,
                status_code,
                content_type,
                etag,
                last_modified,
                body,
                now,
                expires_at,
            ),
        )
        await self.db.conn.commit()

    async def prune_expired(self) -> int:
        """Delete expired rows from http_cache and return the count removed."""
        now = int(self._clock())
        cur = await self.db.conn.execute(
            "DELETE FROM http_cache WHERE expires_at <= ?",
            (now,),
        )
        await self.db.conn.commit()
        return cur.rowcount if cur.rowcount is not None else 0
