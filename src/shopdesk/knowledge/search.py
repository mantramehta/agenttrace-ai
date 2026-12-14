"""Policy search for the agent: one prebuilt `VectorIndex` plus explicit retrieval settings.

This object is the injectable retrieval dependency of a RAG-enabled `ShopDeskAgent`. It holds no
per-call state, so one instance can serve many trials without their evidence mixing: each call
returns a fresh `RetrievalRecord`, which the dispatcher stores on that call's own outcome.

There are no default settings (like models, they are chosen explicitly). The evidence budget must
hold at least one maximum-size chunk, so the best candidate always fits and is never cut.
"""

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agenttrace.rag import (
    MAX_CHUNK_CHARS,
    EmbeddingCache,
    EmbeddingClient,
    RetrievalRecord,
    VectorIndex,
    select_evidence,
)
from shopdesk.knowledge import load_policy_chunks

MAX_TOP_K = 10
MAX_EVIDENCE_CHARS = 20_000


class PolicySearchSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    top_k: int = Field(ge=1, le=MAX_TOP_K)
    min_score: float | None  # cosine similarity in [-1, 1]; None = no threshold
    max_evidence_chars: int = Field(ge=MAX_CHUNK_CHARS, le=MAX_EVIDENCE_CHARS)

    @field_validator("min_score")
    @classmethod
    def _cosine_range(cls, value: float | None) -> float | None:
        if value is not None and not -1.0 <= value <= 1.0:  # NaN fails this comparison too
            raise ValueError("min_score is a cosine similarity between -1 and 1")
        return value


class PolicySearch:
    def __init__(self, index: VectorIndex, settings: PolicySearchSettings) -> None:
        self.index = index
        self.settings = settings

    def search(self, query: str) -> RetrievalRecord:
        """Search and select evidence. Provider and index failures propagate unchanged."""
        result = self.index.search(
            query, top_k=self.settings.top_k, min_score=self.settings.min_score
        )
        return select_evidence(result, max_chars=self.settings.max_evidence_chars)


def build_policy_search(
    client: EmbeddingClient, cache_dir: Path, settings: PolicySearchSettings
) -> PolicySearch:
    """Embed (or load from the cache) the policy corpus once and wrap it for the agent."""
    chunks = load_policy_chunks()
    index = VectorIndex.build(chunks, client, EmbeddingCache(cache_dir, client))
    return PolicySearch(index, settings)
