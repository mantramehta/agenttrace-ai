"""Test-only deterministic embedding client. Never used outside tests; makes no network calls.

Vectors are derived from a hash of the text, so equal text gives equal vectors and different
text (almost surely) differs. They carry no meaning and are never presented as model output.
"""

import hashlib
from collections.abc import Sequence

from agenttrace.rag import EmbeddingProviderError, Vector


class FakeEmbeddingClient:
    provider = "fake"

    def __init__(self, model_id: str = "fake-hash-embedding", dimensions: int = 8) -> None:
        self.model_id = model_id
        self.dimensions = dimensions
        self.calls: list[list[str]] = []  # the texts of each embed_documents call
        self.query_calls: list[str] = []
        self.fail_with: Exception | None = None
        self.override: list[Vector] | None = None  # force a (possibly bad) response

    def _vector(self, text: str) -> Vector:
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        return tuple(digest[i % len(digest)] / 255 for i in range(self.dimensions))

    def embed_documents(self, texts: Sequence[str]) -> list[Vector]:
        self.calls.append(list(texts))
        if self.fail_with is not None:
            raise self.fail_with
        if self.override is not None:
            return self.override
        return [self._vector(t) for t in texts]

    def embed_query(self, text: str) -> Vector:
        self.query_calls.append(text)
        if self.fail_with is not None:
            raise self.fail_with
        return self._vector("query:" + text)  # differs from the document vector, like a real model


def boom() -> Exception:
    return EmbeddingProviderError("embedding request failed (fake)")
