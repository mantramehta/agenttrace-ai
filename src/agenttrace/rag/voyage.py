"""Voyage AI embedding adapter: the one real provider (Anthropic has no embeddings API).

Facts checked against the provider's docs on 2026-12-13: `POST https://api.voyageai.com/v1/embeddings`,
bearer-token auth, body `{input, model, input_type, output_dimension}`, response
`{data: [{embedding, index}], model, usage: {total_tokens}}`. Pricing for `voyage-4-lite` is
$0.02 per million tokens, with the first 200M tokens free per account.

There is no default model or dimension: the caller chooses both. The key comes from the
`VOYAGE_API_KEY` environment variable only. Requests use the standard library (no new dependency)
through an injectable `send` function, so tests use no network. There are no automatic retries:
a failed request raises, and rerunning is cheap because successful vectors are cached.
"""

import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from pydantic import SecretStr

from agenttrace.rag.embeddings import (
    EmbeddingProviderError,
    EmbeddingResponseError,
    Vector,
    check_texts,
    validate_vector,
)

ENDPOINT = "https://api.voyageai.com/v1/embeddings"
API_KEY_ENV = "VOYAGE_API_KEY"
MAX_BATCH = 128  # texts per request (the provider allows 1,000; small batches keep requests small)
TIMEOUT_SECONDS = 30.0

# (url, headers, body, timeout) -> (HTTP status, response body). Raises OSError on network failure.
Send = Callable[[str, Mapping[str, str], bytes, float], tuple[int, bytes]]


def urllib_send(
    url: str, headers: Mapping[str, str], body: bytes, timeout: float
) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:  # non-2xx: report the status, drop the body
        return exc.code, b""


class VoyageEmbeddingClient:
    provider = "voyage"
    # Only this class declares a real-provider origin. The cache keeps vectors from any other client
    # (fakes, scripted or injected clients, even ones that claim provider "voyage") in a separate
    # `unverified/` area, so they can never be read back as real Voyage vectors.
    origin = "provider"

    def __init__(
        self, *, api_key: SecretStr, model_id: str, dimensions: int, send: Send = urllib_send
    ) -> None:
        if not api_key.get_secret_value().strip():
            raise ValueError("api_key must not be empty")
        if not model_id.strip() or dimensions < 1:
            raise ValueError("model_id and a positive dimensions are required")
        self._api_key = api_key
        self.model_id = model_id
        self.dimensions = dimensions
        self._send = send

    @classmethod
    def from_env(
        cls, *, model_id: str, dimensions: int, environ: Mapping[str, str] | None = None
    ) -> "VoyageEmbeddingClient":
        key = (os.environ if environ is None else environ).get(API_KEY_ENV, "").strip()
        if not key:
            raise EmbeddingProviderError(f"{API_KEY_ENV} is not set")
        return cls(api_key=SecretStr(key), model_id=model_id, dimensions=dimensions)

    def embed_documents(self, texts: Sequence[str]) -> list[Vector]:
        check_texts(texts)
        vectors: list[Vector] = []
        for start in range(0, len(texts), MAX_BATCH):  # an empty list makes no request
            vectors.extend(self._request(list(texts[start : start + MAX_BATCH]), "document"))
        return vectors

    def embed_query(self, text: str) -> Vector:
        check_texts([text])
        return self._request([text], "query")[0]

    def _request(self, texts: list[str], input_type: str) -> list[Vector]:
        body = json.dumps(
            {
                "input": texts,
                "model": self.model_id,
                "input_type": input_type,
                "output_dimension": self.dimensions,
                "truncation": False,  # fail on over-long text instead of silently cutting it
            }
        ).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {self._api_key.get_secret_value()}",
            "Content-Type": "application/json",
        }
        try:
            status, raw = self._send(ENDPOINT, headers, body, TIMEOUT_SECONDS)
        except (OSError, TimeoutError) as exc:  # URLError and socket timeouts are OSErrors
            raise EmbeddingProviderError(
                f"embedding request failed ({type(exc).__name__})"
            ) from None
        if not 200 <= status < 300:
            raise EmbeddingProviderError(f"embedding request rejected (HTTP {status})")
        return self._parse(raw, expected=len(texts))

    def _parse(self, raw: bytes, *, expected: int) -> list[Vector]:
        try:
            body: Any = json.loads(raw)
        except ValueError:
            raise EmbeddingResponseError("response is not valid JSON") from None
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, list) or len(data) != expected:
            raise EmbeddingResponseError(f"expected {expected} embeddings in the response")
        if body.get("model") != self.model_id:
            raise EmbeddingResponseError("response model does not match the requested model")
        by_index: dict[int, Vector] = {}
        for item in data:
            index = item.get("index") if isinstance(item, dict) else None
            if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < expected:
                raise EmbeddingResponseError("embedding has a missing or invalid index")
            if index in by_index:
                raise EmbeddingResponseError("embedding index is repeated")
            by_index[index] = validate_vector(item.get("embedding"), self.dimensions)
        return [by_index[i] for i in range(expected)]
