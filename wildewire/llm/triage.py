"""Batch editorial triage with 3-step parsing (<think> strip, Pydantic, json_repair) and split retry."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence

import json_repair
from pydantic import BaseModel, Field, ValidationError

from wildewire.config import WildeWireSettings
from wildewire.llm.client import LlamaServerClient, LlamaServerError
from wildewire.llm.prompts import (
    PROMPT_VERSION,
    SYSTEM_PROMPT,
    TRIAGE_JSON_SCHEMA,
    TriageBatchPayload,
    TriageItemPayload,
    build_batch_user_prompt,
)
from wildewire.models import IntentClassification, StoredQuery
from wildewire.storage.db import RadarDB

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_UNCLOSED_THINK_RE = re.compile(r"<think>.*?(?=[{\[])", re.DOTALL | re.IGNORECASE)
_THINK_TAG_RE = re.compile(r"</?think>", re.IGNORECASE)
_FENCE_RE = re.compile(
    r"^\s*```(?:json)?\s*\r?\n?(.*?)\r?\n?\s*```\s*$",
    re.DOTALL | re.IGNORECASE,
)


class TriageReport(BaseModel):
    """Summary of an offline LLM triage run."""

    total_requested: int
    classified: int
    failed_query_ids: list[int] = Field(default_factory=list)
    batches_sent: int = 0
    repaired_batches: int = 0
    split_retries: int = 0
    warnings: list[str] = Field(default_factory=list)


def strip_think_and_fences(raw_text: str) -> str:
    """Strip accidental <think> blocks and markdown code fences from model output."""
    cleaned = _THINK_BLOCK_RE.sub("", raw_text)
    cleaned = _UNCLOSED_THINK_RE.sub("", cleaned)
    cleaned = _THINK_TAG_RE.sub("", cleaned).strip()

    fence_match = _FENCE_RE.match(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    return cleaned


def _validate_decoded_object(obj: object) -> TriageBatchPayload:
    if isinstance(obj, list):
        return TriageBatchPayload.model_validate({"items": obj})
    if isinstance(obj, dict):
        return TriageBatchPayload.model_validate(obj)
    raise ValueError(f"Expected JSON object or list, got {type(obj).__name__}")


def parse_triage_response(
    raw_text: str,
    *,
    expected_ids: set[int],
) -> tuple[list[TriageItemPayload], bool]:
    """Parse LLM JSON via 3-step pipeline: strip -> Pydantic -> json_repair fallback."""
    cleaned = strip_think_and_fences(raw_text)
    used_repair = False
    batch_payload: TriageBatchPayload | None = None

    # Step 2: Direct strict JSON / Pydantic validation
    try:
        parsed_obj = json.loads(cleaned)
        batch_payload = _validate_decoded_object(parsed_obj)
    except (ValueError, ValidationError):
        # Step 3: json_repair fallback
        repaired_obj = json_repair.repair_json(cleaned, return_objects=True)
        batch_payload = _validate_decoded_object(repaired_obj)
        used_repair = True

    deduped: list[TriageItemPayload] = []
    seen_ids: set[int] = set()
    for item in batch_payload.items:
        if item.query_id not in expected_ids or item.query_id in seen_ids:
            continue
        seen_ids.add(item.query_id)
        deduped.append(item)

    if expected_ids and not deduped:
        raise ValueError("No valid triage items matched the batch query_ids")

    return deduped, used_repair


class EditorialTriager:
    """Batch-classify deduplicated queries via local Qwen3 llama-server."""

    def __init__(
        self,
        db: RadarDB,
        llm: LlamaServerClient,
        settings: WildeWireSettings | None = None,
        *,
        batch_size: int | None = None,
        prompt_version: str = PROMPT_VERSION,
    ) -> None:
        self.db = db
        self.llm = llm
        self.settings = settings or llm.settings
        resolved_batch = batch_size if batch_size is not None else self.settings.llm_batch_size
        self.batch_size = max(1, min(40, int(resolved_batch)))
        self.prompt_version = prompt_version

    async def _process_batch(
        self,
        batch: list[StoredQuery],
        *,
        allow_split: bool,
        report: TriageReport,
    ) -> list[IntentClassification]:
        if not batch:
            return []

        expected_ids = {q.id for q in batch}
        user_prompt = build_batch_user_prompt(batch, include_no_think=True)
        report.batches_sent += 1

        try:
            raw_content = await self.llm.chat_completion_json(
                system_prompt=SYSTEM_PROMPT,
                user_prompt=user_prompt,
                json_schema=TRIAGE_JSON_SCHEMA,
            )
            items, used_repair = parse_triage_response(
                raw_content,
                expected_ids=expected_ids,
            )
            if used_repair:
                report.repaired_batches += 1
        except (LlamaServerError, ValueError, ValidationError) as exc:
            if allow_split and len(batch) > 1:
                report.split_retries += 1
                mid = len(batch) // 2
                left = await self._process_batch(
                    batch[:mid], allow_split=False, report=report
                )
                right = await self._process_batch(
                    batch[mid:], allow_split=False, report=report
                )
                return left + right

            report.failed_query_ids.extend(q.id for q in batch)
            report.warnings.append(
                f"Batch of {len(batch)} queries failed triage: {exc}"
            )
            return []

        returned_ids = {item.query_id for item in items}
        missing_ids = [q.id for q in batch if q.id not in returned_ids]
        if missing_ids:
            report.failed_query_ids.extend(missing_ids)
            report.warnings.append(
                f"LLM omitted {len(missing_ids)} query_id(s): {missing_ids}"
            )

        return [
            IntentClassification(
                query_id=item.query_id,
                canonical_topic=item.canonical_topic.strip(),
                intent_bucket=item.intent_bucket,
                angle_score=item.angle_score,
                rationale=item.rationale.strip(),
                model_name=self.settings.llm_model,
                prompt_version=self.prompt_version,
            )
            for item in items
        ]

    async def triage_queries(self, queries: Sequence[StoredQuery]) -> TriageReport:
        """Classify a sequence of queries in bounded batches and persist results."""
        query_list = list(queries)
        report = TriageReport(total_requested=len(query_list), classified=0)

        for start in range(0, len(query_list), self.batch_size):
            batch = query_list[start : start + self.batch_size]
            classifications = await self._process_batch(
                batch, allow_split=True, report=report
            )
            for classification in classifications:
                await self.db.upsert_intent_classification(classification)
                report.classified += 1

        return report

    async def triage_unclassified(
        self,
        *,
        seed_filter: str | None = None,
        limit: int | None = None,
    ) -> TriageReport:
        """Fetch unclassified canonical queries and run batch triage."""
        pending = await self.db.list_unclassified_canonical_queries(
            model_name=self.settings.llm_model,
            prompt_version=self.prompt_version,
            limit=limit,
            seed_filter=seed_filter,
        )
        return await self.triage_queries(pending)
