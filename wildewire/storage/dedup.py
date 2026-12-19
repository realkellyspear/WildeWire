"""Two-stage hybrid deduplication: FTS5 candidate retrieval + RapidFuzz re-ranking."""

from __future__ import annotations

from rapidfuzz import fuzz

from wildewire.models import DedupMatch, DedupReport, StoredQuery
from wildewire.storage.db import RadarDB


class HybridDeduplicator:
    """Merge near-duplicate queries under the highest-scoring canonical phrase."""

    def __init__(
        self,
        db: RadarDB,
        *,
        threshold: float = 90.0,
        candidate_limit: int = 80,
    ) -> None:
        self.db = db
        self.threshold = threshold
        self.candidate_limit = candidate_limit

    @staticmethod
    def _priority_key(query: StoredQuery) -> tuple[int, int, int, int]:
        """Rank candidate canonicals: relevance -> cross-engine count -> observations -> earliest id."""
        return (
            query.relevance_score if query.relevance_score is not None else -1,
            query.cross_engine_count,
            query.observation_count,
            -query.id,
        )

    async def find_candidates(self, query: StoredQuery) -> list[StoredQuery]:
        """Stage 1: Retrieve top canonical candidates via FTS5 porter + trigram indexes."""
        porter_hits = await self.db.search_porter(
            query.normalized_phrase, limit=self.candidate_limit
        )
        trigram_hits = await self.db.search_trigram(
            query.normalized_phrase, limit=self.candidate_limit
        )

        by_id: dict[int, StoredQuery] = {}
        for candidate, _score in porter_hits + trigram_hits:
            if candidate.id == query.id:
                continue
            if candidate.canonical_id is not None:
                continue
            by_id.setdefault(candidate.id, candidate)

        return list(by_id.values())

    async def deduplicate(self) -> DedupReport:
        """Run Stage 1 FTS5 retrieval + Stage 2 RapidFuzz token_sort_ratio merging."""
        all_canonicals = await self.db.list_canonical_queries()
        ordered = sorted(all_canonicals, key=self._priority_key, reverse=True)

        merged_ids: set[int] = set()
        merges: list[DedupMatch] = []

        for q in ordered:
            if q.id in merged_ids:
                continue

            candidates = await self.find_candidates(q)
            for cand in candidates:
                if cand.id in merged_ids:
                    continue

                score = float(
                    fuzz.token_sort_ratio(q.normalized_phrase, cand.normalized_phrase)
                )
                if score < self.threshold:
                    continue

                if self._priority_key(q) >= self._priority_key(cand):
                    winner, loser = q, cand
                else:
                    winner, loser = cand, q

                await self.db.mark_duplicate(loser.id, winner.id, score)
                merged_ids.add(loser.id)
                merges.append(
                    DedupMatch(
                        duplicate_id=loser.id,
                        canonical_id=winner.id,
                        similarity=score,
                    )
                )
                if loser.id == q.id:
                    break

        return DedupReport(
            scanned=len(all_canonicals),
            merged=len(merges),
            canonical_count=len(all_canonicals) - len(merges),
            merges=merges,
        )
