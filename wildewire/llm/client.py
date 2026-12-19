"""Async client for local llama-server (Qwen3 non-thinking + non-greedy sampling)."""

from __future__ import annotations

from typing import Any

import httpx

from wildewire.config import WildeWireSettings


class LlamaServerError(RuntimeError):
    """Raised when local llama-server fails or returns an invalid completion payload."""


class LlamaServerClient:
    """OpenAI-compatible HTTP client targeting local llama-server."""

    def __init__(
        self,
        settings: WildeWireSettings | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_seconds: float = 120.0,
    ) -> None:
        self.settings = settings or WildeWireSettings()
        if self.settings.llm_temperature <= 0.0:
            raise ValueError(
                "Greedy decoding (temperature=0) is disallowed for Qwen3; "
                "configure llm_temperature > 0 (recommended 0.7)."
            )
        self._transport = transport
        self._timeout = timeout_seconds
        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> LlamaServerClient:
        await self.open()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()

    async def open(self) -> None:
        """Open the underlying httpx.AsyncClient."""
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.settings.llm_base_url.rstrip("/"),
                timeout=self._timeout,
                transport=self._transport,
            )

    async def close(self) -> None:
        """Close the underlying httpx.AsyncClient."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    @property
    def client(self) -> httpx.AsyncClient:
        """Return the active httpx.AsyncClient or raise if not opened."""
        if self._client is None:
            raise RuntimeError(
                "LlamaServerClient is not open. Use 'async with LlamaServerClient(...)'."
            )
        return self._client

    async def health_check(self) -> bool:
        """Probe llama-server /models to check if local inference is reachable."""
        try:
            resp = await self.client.get("/models", timeout=3.0)
            return resp.status_code == 200
        except httpx.HTTPError:
            return False

    async def chat_completion_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any],
        max_tokens: int = 2048,
    ) -> str:
        """Execute a non-thinking, schema-constrained chat completion against llama-server."""
        body: dict[str, Any] = {
            "model": self.settings.llm_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": self.settings.llm_temperature,
            "top_p": self.settings.llm_top_p,
            "top_k": self.settings.llm_top_k,
            "min_p": self.settings.llm_min_p,
            "presence_penalty": self.settings.llm_presence_penalty,
            "max_tokens": max_tokens,
            "chat_template_kwargs": {"enable_thinking": False},
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "wildewire_triage_batch",
                    "strict": True,
                    "schema": json_schema,
                },
            },
        }

        try:
            resp = await self.client.post("/chat/completions", json=body)
        except httpx.HTTPError as exc:
            raise LlamaServerError(f"llama-server request failed: {exc}") from exc

        if resp.status_code != 200:
            raise LlamaServerError(
                f"llama-server returned HTTP {resp.status_code}: {resp.text[:300]}"
            )

        try:
            payload = resp.json()
            content = payload["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LlamaServerError(
                f"Malformed llama-server completion envelope: {exc}"
            ) from exc

        if not isinstance(content, str) or not content.strip():
            raise LlamaServerError("llama-server returned empty message content")

        return content
