"""Generic retrieval building blocks: documents, heading-based chunks, stable ids.

Nothing here knows about any particular agent or corpus. Embedding clients and the disk
cache live here too; exact vector search is in `retrieval.py`.
"""

from agenttrace.rag.cache import EmbeddingCache, EmbeddingResult
from agenttrace.rag.chunking import (
    MAX_CHUNK_CHARS,
    ChunkingError,
    build_chunks,
    chunk_document,
    corpus_sha256,
)
from agenttrace.rag.documents import DocumentError, parse_document
from agenttrace.rag.embeddings import (
    EmbeddingClient,
    EmbeddingError,
    EmbeddingProviderError,
    EmbeddingResponseError,
    Vector,
)
from agenttrace.rag.evidence import (
    RetrievalRecord,
    RetrievedCandidate,
    SuppliedEvidence,
    select_evidence,
)
from agenttrace.rag.models import Chunk, Document
from agenttrace.rag.retrieval import RetrievalError, SearchHit, SearchResult, VectorIndex
from agenttrace.rag.voyage import VoyageEmbeddingClient

__all__ = [
    "MAX_CHUNK_CHARS",
    "Chunk",
    "EmbeddingCache",
    "EmbeddingClient",
    "EmbeddingError",
    "EmbeddingProviderError",
    "EmbeddingResponseError",
    "EmbeddingResult",
    "Vector",
    "RetrievalError",
    "RetrievalRecord",
    "RetrievedCandidate",
    "SearchHit",
    "SearchResult",
    "SuppliedEvidence",
    "VectorIndex",
    "VoyageEmbeddingClient",
    "ChunkingError",
    "Document",
    "DocumentError",
    "build_chunks",
    "chunk_document",
    "corpus_sha256",
    "parse_document",
    "select_evidence",
]
