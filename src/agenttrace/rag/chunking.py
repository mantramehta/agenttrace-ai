"""Heading-based chunking: one chunk per markdown section that has body text.

Deterministic and pure: the same document always gives the same chunks, ids and hashes.

Rules:
  * Headings are ATX headings `#` to `###`. Lines inside ``` fences are never headings.
  * A chunk holds the text under one heading, up to the next heading of any level. A heading
    with no text of its own (just a parent of sub-headings) makes no chunk but stays in the
    `heading_path` of its children.
  * Text before the first heading becomes a chunk with an empty heading path (id `<doc>#intro`).
  * Sections are never split or merged. A section over MAX_CHUNK_CHARS is an error, so authors
    fix the document instead of silently getting arbitrary cut points.
"""

import hashlib
import re
from collections.abc import Iterable

from agenttrace.rag.models import Chunk, Document

MAX_CHUNK_CHARS = 3_000
_HEADING = re.compile(r"^(#{1,3})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_FENCE = re.compile(r"^[ \t]*(```|~~~)")


class ChunkingError(ValueError):
    """The document or corpus cannot be chunked safely."""


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:64].strip("-")
    return slug or "section"


def _sections(body: str) -> list[tuple[tuple[str, ...], str]]:
    """Split into (heading_path, text) pairs, dropping sections with no text."""
    sections: list[tuple[tuple[str, ...], str]] = []
    stack: list[tuple[int, str]] = []  # (level, title) of the open headings
    current: list[str] = []
    in_fence = False

    def flush() -> None:
        text = "\n".join(current).strip()
        if text:
            sections.append((tuple(title for _, title in stack), text))
        current.clear()

    for line in body.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if _FENCE.match(line):
            in_fence = not in_fence
        match = None if in_fence else _HEADING.match(line)
        if match is None:
            current.append(line)
            continue
        flush()
        level = len(match.group(1))
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, match.group(2).strip()))
    flush()
    return sections


def chunk_document(document: Document) -> tuple[Chunk, ...]:
    sections = _sections(document.body)
    if not sections:
        raise ChunkingError(f"{document.doc_id}: no section has any text")
    chunks: list[Chunk] = []
    used: dict[str, int] = {}
    for index, (path, text) in enumerate(sections):
        if len(text) > MAX_CHUNK_CHARS:
            where = " > ".join(path) or "intro"
            raise ChunkingError(
                f"{document.doc_id}: section '{where}' has {len(text)} characters "
                f"(limit {MAX_CHUNK_CHARS}); split it with a heading"
            )
        slug = _slug(" ".join(path)) if path else "intro"
        used[slug] = used.get(slug, 0) + 1
        suffix = "" if used[slug] == 1 else f"-{used[slug]}"  # repeated heading in one document
        chunks.append(
            Chunk(
                chunk_id=f"{document.doc_id}#{slug}{suffix}",
                doc_id=document.doc_id,
                doc_version=document.version,
                doc_title=document.title,
                heading_path=path,
                section_index=index,
                text=text,
                tags=document.tags,
            )
        )
    return tuple(chunks)


def build_chunks(documents: Iterable[Document]) -> tuple[Chunk, ...]:
    """Chunk a whole corpus. Duplicate document ids are an error (never silently overwritten)."""
    seen: set[str] = set()
    chunks: list[Chunk] = []
    for document in documents:
        if document.doc_id in seen:
            raise ChunkingError(f"duplicate document id: {document.doc_id}")
        seen.add(document.doc_id)
        chunks.extend(chunk_document(document))
    ids = [c.chunk_id for c in chunks]
    if len(set(ids)) != len(ids):  # e.g. headings "A", "A", "A 2" give a, a-2, a-2
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        raise ChunkingError(f"duplicate chunk ids: {dupes}")
    return tuple(chunks)


def corpus_sha256(chunks: Iterable[Chunk]) -> str:
    """One hash for 'which exact corpus was used', for later tracing. Order-independent.

    It covers each chunk's id, its document version and its content hash. Unlike the content hash
    alone, a version-only change gives a new fingerprint (the evidence version differs), while
    the embedding cache, keyed by content hash, still reuses the vectors.
    """
    lines = sorted(f"{c.chunk_id}:{c.doc_version}:{c.content_sha256}" for c in chunks)
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()
