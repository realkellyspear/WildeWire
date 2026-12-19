"""Runtime configuration for WildeWire."""

from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class WildeWireSettings(BaseSettings):
    """Application settings loaded from environment variables (WILDEWIRE_*)."""

    model_config = SettingsConfigDict(env_prefix="WILDEWIRE_", extra="ignore")

    db_path: Path = Path("radar.db")
    wikimedia_user_agent: str | None = (
        "WildeWire/1.0.0 (https://github.com/realkellyspear/WildeWire)"
    )
    default_user_agent: str = "WildeWire/1.0.0 (+local-editorial-research)"

    dedup_threshold: float = Field(default=90.0, ge=80.0, le=100.0)
    dedup_candidate_limit: int = Field(default=80, ge=10, le=500)

    http_timeout_seconds: float = Field(default=20.0, gt=0.0)
    backoff_base_seconds: float = Field(default=30.0, gt=0.0)
    circuit_breaker_threshold: int = Field(default=3, ge=1)
    circuit_breaker_cooldown_seconds: float = Field(default=300.0, gt=0.0)

    # Local llama-server defaults (Qwen3 non-thinking mode + non-greedy sampling)
    llm_base_url: str = "http://127.0.0.1:8080/v1"
    llm_model: str = "Qwen3-8B-Q4_K_M"
    llm_temperature: float = Field(default=0.7, gt=0.0, le=2.0)
    llm_top_p: float = Field(default=0.8, gt=0.0, le=1.0)
    llm_top_k: int = Field(default=20, ge=1)
    llm_min_p: float = Field(default=0.0, ge=0.0, le=1.0)
    llm_presence_penalty: float = Field(default=0.35, ge=0.0, le=2.0)
    llm_enable_thinking: bool = False
    llm_batch_size: int = Field(default=30, ge=1, le=40)
