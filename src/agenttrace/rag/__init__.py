"""Generic retrieval building blocks: documents, heading-based chunks, stable ids.

Nothing here knows about any particular agent or corpus. Embeddings and search come in later
milestones and will build on `Chunk`.
"""

from agenttrace.rag.chunking import (
    MAX_CHUNK_CHARS,
    ChunkingError,
    build_chunks,
    chunk_document,
    corpus_sha256,
)
from agenttrace.rag.documents import DocumentError, parse_document
from agenttrace.rag.models import Chunk, Document

__all__ = [
    "MAX_CHUNK_CHARS",
    "Chunk",
    "ChunkingError",
    "Document",
    "DocumentError",
    "build_chunks",
    "chunk_document",
    "corpus_sha256",
    "parse_document",
]
