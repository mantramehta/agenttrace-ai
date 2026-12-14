"""Disk cache for chunk embeddings, keyed by (model id, exact chunk content hash).

Because the key is `Chunk.content_sha256`, an unchanged chunk is a hit even when its document's
version changed, and an edited chunk is a miss. A different model never reads another model's
vectors (separate directory, and the identity is re-checked inside every entry).

  <cache_dir>/<provider>/<model>/d<dimensions>/<content_sha256>.json          (real provider)
  <cache_dir>/unverified/<provider>/<model>/d<dimensions>/<content_sha256>.json  (anything else)
      = {schema_version, origin, provider, model_id, dimensions, input_type, content_sha256, vector}

Origin: a client is a real provider only if it declares `origin = "provider"` (only
`VoyageEmbeddingClient` does). Every other client, whatever provider name it claims, is
"unverified": its entries live under `unverified/`, carry that origin, and are never read by a
provider client (or the reverse). A label alone therefore cannot turn fake vectors into real ones.
The origin is declared by code, not proven cryptographically: a file written by hand into the
provider area is still trusted if it validates.

Only chunk (document) embeddings are cached; query embeddings are never stored, and every entry
says `input_type = "document"`. Provider, model and dimensions are in the directory path, so
different configurations never share or overwrite files, and each is checked again inside the entry.

Reads validate everything; an entry that is unreadable, malformed, or for a different
provider/model/dimension/hash counts as `cache_invalid` and is recomputed, never trusted.
Writes are atomic (temp file + replace). Nothing is written unless the whole provider response
validated, so a failed or partial response leaves no cache entry. The cache directory belongs in
`.cache/` (gitignored); it holds only vectors of synthetic text, but still never goes in Git.
"""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

from agenttrace.rag.embeddings import (
    EmbeddingClient,
    EmbeddingResponseError,
    Vector,
    validate_vector,
)
from agenttrace.rag.models import Chunk
from agenttrace.runner.storage import atomic_write_text

SCHEMA_VERSION = 2
UNVERIFIED = "unverified"
PROVIDER = "provider"
INPUT_TYPE = "document"
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def origin_of(client: EmbeddingClient) -> str:
    """The origin: "provider" only if the client declares it (the Voyage adapter)."""
    return PROVIDER if getattr(client, "origin", None) == PROVIDER else UNVERIFIED


def _safe(text: str) -> str:
    """A single path component: no separators or dots-only names."""
    return _SAFE_NAME.sub("_", text).strip(".") or "_"


class _Entry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    schema_version: int
    origin: str
    provider: str
    model_id: str
    dimensions: int
    input_type: str
    content_sha256: str
    vector: list[float]


@dataclass(frozen=True)
class EmbeddingResult:
    """`vectors[i]` belongs to `chunks[i]`. Counts are per distinct chunk hash."""

    vectors: tuple[Vector, ...]
    cache_hits: int
    cache_misses: int  # distinct hashes sent to the provider
    cache_invalid: int  # entries found but rejected (a subset of the misses)


class EmbeddingCache:
    def __init__(self, directory: Path, client: EmbeddingClient) -> None:
        self._client = client
        self._origin = origin_of(client)
        root = directory if self._origin == PROVIDER else directory / UNVERIFIED
        self._dir = root.joinpath(
            _safe(client.provider), _safe(client.model_id), f"d{client.dimensions}"
        )

    def _path(self, content_sha256: str) -> Path:
        if not _SHA256.match(content_sha256):  # also blocks path tricks in the file name
            raise ValueError("content_sha256 must be 64 lowercase hex characters")
        return self._dir / f"{content_sha256}.json"

    def get(self, content_sha256: str) -> Vector | None:
        """The cached vector, or None if absent. Raises ValueError for an invalid entry."""
        path = self._path(content_sha256)
        if not path.exists():
            return None
        try:
            entry = _Entry.model_validate(json.loads(path.read_text(encoding="utf-8")))
            vector = validate_vector(entry.vector, self._client.dimensions)
        except (OSError, ValueError, ValidationError, EmbeddingResponseError):
            raise ValueError("cache entry is unreadable or invalid") from None
        if (
            entry.schema_version != SCHEMA_VERSION
            or entry.origin != self._origin
            or entry.provider != self._client.provider
            or entry.model_id != self._client.model_id
            or entry.dimensions != self._client.dimensions
            or entry.input_type != INPUT_TYPE
            or entry.content_sha256 != content_sha256
        ):
            raise ValueError("cache entry belongs to a different provider, model or text")
        return vector

    def put(self, content_sha256: str, vector: Vector) -> None:
        checked = validate_vector(list(vector), self._client.dimensions)
        entry = _Entry(
            schema_version=SCHEMA_VERSION,
            origin=self._origin,
            provider=self._client.provider,
            model_id=self._client.model_id,
            dimensions=self._client.dimensions,
            input_type=INPUT_TYPE,
            content_sha256=content_sha256,
            vector=list(checked),
        )
        path = self._path(content_sha256)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, json.dumps(entry.model_dump(), allow_nan=False) + "\n")

    def embed_chunks(self, chunks: Sequence[Chunk]) -> EmbeddingResult:
        """Vectors for `chunks`, calling the provider only for hashes not already cached."""
        found: dict[str, Vector] = {}
        missing: dict[str, str] = {}  # content hash -> text to embed (one request per hash)
        hits = invalid = 0
        for chunk in chunks:
            key = chunk.content_sha256
            if key in found or key in missing:
                continue
            try:
                cached = self.get(key)
            except ValueError:
                cached, invalid = None, invalid + 1
            if cached is None:
                missing[key] = chunk.embedding_text
            else:
                found[key] = cached
                hits += 1
        if missing:
            keys = list(missing)
            vectors = self._client.embed_documents([missing[k] for k in keys])
            if len(vectors) != len(keys):  # a misbehaving client must not be partly cached
                raise EmbeddingResponseError("client returned the wrong number of vectors")
            checked = [validate_vector(list(v), self._client.dimensions) for v in vectors]
            for key, vector in zip(keys, checked, strict=True):  # only after all validated
                self.put(key, vector)
                found[key] = vector
        return EmbeddingResult(
            vectors=tuple(found[c.content_sha256] for c in chunks),
            cache_hits=hits,
            cache_misses=len(missing),
            cache_invalid=invalid,
        )
