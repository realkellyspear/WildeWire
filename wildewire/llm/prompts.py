"""Editorial triage prompts, Pydantic payload models, and flat GBNF JSON schema."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, Field

from wildewire.models import IntentBucket, StoredQuery

PROMPT_VERSION = "v1"

SYSTEM_PROMPT = """You are an investigative editorial SEO analyst. Classify each search query into exactly one writer-focused intent bucket:
1. buyer_regret_friction: cancellations, hidden fees, billing surprises, reliability complaints, or post-purchase pain.
2. unanswered_how_to: specific multi-constraint workflows, troubleshooting, or edge-case questions poorly served by generic summaries.
3. switching_comparison: "X vs Y", "alternative to X", or "migrate from X" evaluation queries.
4. emerging_story_spike: breaking news, sudden outages, policy changes, or surging discourse topics.
5. commodity_definition: generic "what is X" or basic glossary lookups easily answered by AI Overviews.

Assign angle_score from 1 (low editorial value / commodity) to 5 (high investigative or buyer-friction leverage), a short canonical_topic label, and a concise 1-sentence rationale.
Return ONLY valid JSON matching the schema, keyed by the exact numeric query_id."""

TRIAGE_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["items"],
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "query_id",
                    "canonical_topic",
                    "intent_bucket",
                    "angle_score",
                    "rationale",
                ],
                "properties": {
                    "query_id": {"type": "integer"},
                    "canonical_topic": {"type": "string", "minLength": 1, "maxLength": 120},
                    "intent_bucket": {
                        "type": "string",
                        "enum": [bucket.value for bucket in IntentBucket],
                    },
                    "angle_score": {"type": "integer", "minimum": 1, "maximum": 5},
                    "rationale": {"type": "string", "minLength": 1, "maxLength": 240},
                },
            },
        }
    },
}


class TriageItemPayload(BaseModel):
    """Validated single-query classification emitted by Qwen3."""

    query_id: int
    canonical_topic: str = Field(min_length=1, max_length=120)
    intent_bucket: IntentBucket
    angle_score: int = Field(ge=1, le=5)
    rationale: str = Field(min_length=1, max_length=240)


class TriageBatchPayload(BaseModel):
    """Validated batch wrapper emitted by Qwen3."""

    items: list[TriageItemPayload]


def build_batch_user_prompt(
    queries: Sequence[StoredQuery],
    *,
    include_no_think: bool = True,
) -> str:
    """Serialize a batch of queries into a compact JSON prompt with optional /no_think."""
    compact_rows = [
        {
            "query_id": q.id,
            "phrase": q.display_phrase,
            "rel": q.relevance_score,
            "engines": q.cross_engine_count,
        }
        for q in queries
    ]
    payload = json.dumps(compact_rows, ensure_ascii=False, separators=(",", ":"))
    prompt = f"Classify these {len(compact_rows)} queries:\n{payload}"
    if include_no_think:
        prompt += "\n/no_think"
    return prompt
