"""Exact vector retrieval: embed the chunks once, then rank them by cosine similarity.

`VectorIndex.build` embeds the chunks through the `EmbeddingCache` (so unchanged chunks cost no
provider call), checks every vector, and keeps one row per chunk. `search` embeds the query with
the same client and scores every row with a single matrix product. Nothing is approximate and
nothing is persisted here: the index is a snapshot of one corpus under one embedding configuration.

Scores are cosine similarities in [-1, 1] (not percentages). Rows are normalized once at build,
so a score is a plain dot product. Scores are rounded to 12 decimals so float noise cannot
reorder rows that are mathematically equal. Order is: higher score first, ties by `chunk_id`
ascending. A hit needs `score >= min_score` when a threshold is given.

Four outcomes are kept apart, and only the first two are "a search that worked":
  * matches found                          -> `SearchResult` with hits
  * no chunk passes the threshold          -> `SearchResult` with `hits == ()`
  * the provider failed or answered badly  -> `EmbeddingProviderError` / `EmbeddingResponseError`
  * the index or a vector is unusable      -> `RetrievalError` (never an empty result)
Bad arguments (blank query, invalid `top_k` or `min_score`) raise `ValueError`.

This module only retrieves and ranks. What is shown to an LLM is chosen later, from `hits`.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from agenttrace.rag.cache import EmbeddingCache
from agenttrace.rag.chunking import corpus_sha256
from agenttrace.rag.embeddings import EmbeddingClient, check_texts, validate_vector
from agenttrace.rag.models import Chunk

SCORE_DECIMALS = 12


class RetrievalError(RuntimeError):
    """The index cannot give a trustworthy answer (empty corpus, zero or duplicate vectors)."""


@dataclass(frozen=True)
class SearchHit:
    """One ranked candidate. It is a candidate only: nothing says it was shown to a model."""

    rank: int  # 1 = best
    score: float  # cosine similarity
    chunk: Chunk  # full provenance and the source text

    @property
    def chunk_id(self) -> str:
        return self.chunk.chunk_id

    @property
    def doc_id(self) -> str:
        return self.chunk.doc_id

    @property
    def doc_version(self) -> int:
        return self.chunk.doc_version

    @property
    def heading_path(self) -> tuple[str, ...]:
        return self.chunk.heading_path

    @property
    def content_sha256(self) -> str:
        return self.chunk.content_sha256


@dataclass(frozen=True)
class SearchResult:
    """A successful search. `hits == ()` means "searched, nothing passed", not an error."""

    query: str
    top_k: int
    min_score: float | None
    hits: tuple[SearchHit, ...]
    chunks_scored: int  # every chunk is scored; filtering happens afterwards
    provider: str
    model_id: str
    dimensions: int
    corpus_sha256: str


def _check_top_k(top_k: object) -> int:
    if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1:
        raise ValueError("top_k must be an integer >= 1")
    return top_k


def _check_min_score(min_score: object) -> float | None:
    if min_score is None:
        return None
    if isinstance(min_score, bool) or not isinstance(min_score, int | float):
        raise ValueError("min_score must be a number or None")
    if not math.isfinite(min_score) or not -1.0 <= min_score <= 1.0:
        raise ValueError("min_score is a cosine similarity and must be between -1 and 1")
    return float(min_score)


def _unit_rows(matrix: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(matrix, axis=1)
    if not np.all(np.isfinite(norms)) or np.any(norms == 0.0):
        raise RetrievalError("a vector has zero or non-finite length; cosine is undefined")
    return matrix / norms[:, None]


class VectorIndex:
    """An immutable snapshot: chunks, their unit vectors, and the embedding configuration."""

    def __init__(self, chunks: Sequence[Chunk], vectors: np.ndarray, client: EmbeddingClient):
        self._client = client
        self.chunks = tuple(chunks)
        self.provider = client.provider
        self.model_id = client.model_id
        self.dimensions = client.dimensions
        self.corpus_sha256 = corpus_sha256(self.chunks)
        self._unit = _unit_rows(vectors)
        self._unit.flags.writeable = False
        self.cache_hits = self.cache_misses = self.cache_invalid = 0  # set by `build`

    @classmethod
    def build(
        cls, chunks: Sequence[Chunk], client: EmbeddingClient, cache: EmbeddingCache
    ) -> "VectorIndex":
        """Embed (or load from cache) every chunk. Provider errors propagate unchanged."""
        if not chunks:
            raise RetrievalError("the corpus has no chunks")
        ids = [c.chunk_id for c in chunks]
        if len(set(ids)) != len(ids):
            raise RetrievalError("duplicate chunk ids in the corpus")
        result = cache.embed_chunks(chunks)  # validates dimensions and finiteness itself
        if len(result.vectors) != len(chunks):
            raise RetrievalError("embedding count does not match the chunk count")
        matrix = np.array(
            [validate_vector(list(v), client.dimensions) for v in result.vectors], dtype=np.float64
        )
        index = cls(chunks, matrix, client)
        index.cache_hits, index.cache_misses = result.cache_hits, result.cache_misses
        index.cache_invalid = result.cache_invalid
        return index

    def search(self, query: str, *, top_k: int, min_score: float | None = None) -> SearchResult:
        check_texts([query])  # blank query is a caller error, caught before any provider call
        top_k = _check_top_k(top_k)
        min_score = _check_min_score(min_score)

        vector = np.array(validate_vector(list(self._client.embed_query(query)), self.dimensions))
        norm = float(np.linalg.norm(vector))
        if not math.isfinite(norm) or norm == 0.0:
            raise RetrievalError("the query vector has zero length; cosine is undefined")
        raw = self._unit @ (vector / norm)
        scores = (
            np.clip(np.round(raw, SCORE_DECIMALS), -1.0, 1.0) + 0.0
        )  # + 0.0 turns -0.0 into 0.0

        order = sorted(range(len(self.chunks)), key=lambda i: (-scores[i], self.chunks[i].chunk_id))
        passing = [i for i in order if min_score is None or scores[i] >= min_score][:top_k]
        hits = tuple(
            SearchHit(rank=rank, score=float(scores[i]), chunk=self.chunks[i])
            for rank, i in enumerate(passing, start=1)
        )
        return SearchResult(
            query=query,
            top_k=top_k,
            min_score=min_score,
            hits=hits,
            chunks_scored=len(self.chunks),
            provider=self.provider,
            model_id=self.model_id,
            dimensions=self.dimensions,
            corpus_sha256=self.corpus_sha256,
        )
