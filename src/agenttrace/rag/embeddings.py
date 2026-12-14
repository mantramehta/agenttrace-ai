"""The embedding interface and the checks every embedding result must pass.

Two kinds of failure are kept apart, and neither is ever replaced by made-up vectors:
  * `EmbeddingProviderError`: the request failed (network, HTTP error, bad credentials).
  * `EmbeddingResponseError`: the provider answered, but the answer is unusable (wrong count,
    wrong dimensions, NaN, malformed JSON).
An empty input list is not a failure: it has an empty result and costs nothing.

Messages carry only safe facts (HTTP status, counts), never request text, credentials, or the
provider's own error text.
"""

import math
from collections.abc import Sequence
from typing import Protocol

Vector = tuple[float, ...]


class EmbeddingError(RuntimeError):
    """Base class for embedding failures."""


class EmbeddingProviderError(EmbeddingError):
    """The request did not produce a usable answer from the provider."""


class EmbeddingResponseError(EmbeddingError):
    """The provider's answer failed validation. Nothing is repaired or guessed."""


class EmbeddingClient(Protocol):
    """Turns text into vectors. A client has one fixed model and one fixed dimension.

    `provider` and `model_id` identify the vector space: vectors from different models are never
    comparable, so both are part of every cache entry. Chunks are embedded as documents;
    search queries (M2.3) are embedded separately with `embed_query`.
    """

    provider: str
    model_id: str
    dimensions: int

    def embed_documents(self, texts: Sequence[str]) -> list[Vector]:
        """One vector per text, in order. All or nothing: raises instead of returning part."""
        ...

    def embed_query(self, text: str) -> Vector: ...


def check_texts(texts: Sequence[str]) -> None:
    """Reject inputs a provider would refuse, before spending a request on them."""
    if isinstance(texts, str):
        raise TypeError("texts must be a sequence of strings, not one string")
    for index, text in enumerate(texts):
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"text {index} is empty or not a string")


def validate_vector(value: object, dimensions: int) -> Vector:
    """A list of exactly `dimensions` finite real numbers (bools and NaN/inf are rejected)."""
    if not isinstance(value, list | tuple):
        raise EmbeddingResponseError("embedding is not a list")
    if len(value) != dimensions:
        raise EmbeddingResponseError(f"embedding has {len(value)} values, expected {dimensions}")
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int | float) or not math.isfinite(item):
            raise EmbeddingResponseError("embedding contains a non-finite or non-numeric value")
    return tuple(float(item) for item in value)
