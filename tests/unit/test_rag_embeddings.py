"""Embedding validation, the Voyage adapter (with an injected transport), and the disk cache."""

import json
from decimal import Decimal
from pathlib import Path

import pytest
from fake_embeddings import FakeEmbeddingClient, boom
from pydantic import SecretStr

from agenttrace.rag import (
    Document,
    EmbeddingCache,
    EmbeddingProviderError,
    EmbeddingResponseError,
    VoyageEmbeddingClient,
    chunk_document,
)
from agenttrace.rag.budget import EmbeddingPrice, MeteredEmbeddingClient
from agenttrace.rag.embeddings import check_texts, validate_vector
from agenttrace.rag.voyage import ENDPOINT, MAX_BATCH

SAME = "## A\n\nsame\n"
PRICE_FOR_TESTS = EmbeddingPrice(input_per_mtok="0.02")  # type: ignore[arg-type]
BODY = "## One\n\nFirst body.\n\n## Two\n\nSecond body.\n\n## Three\n\nThird body.\n"


def chunks(body: str = BODY, version: int = 1, title: str = "Doc"):
    return chunk_document(Document(doc_id="doc-a", version=version, title=title, body=body))


# --- vector validation ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        [1.0, 2.0],  # too short
        [1.0, 2.0, 3.0, 4.0],  # too long
        [1.0, float("nan"), 3.0],
        [1.0, float("inf"), 3.0],
        [1.0, "2", 3.0],
        [1.0, True, 3.0],
        [1.0, None, 3.0],
        "abc",
        None,
    ],
)
def test_validate_vector_rejects_bad_vectors(bad) -> None:
    with pytest.raises(EmbeddingResponseError):
        validate_vector(bad, 3)


def test_validate_vector_accepts_ints_and_floats() -> None:
    assert validate_vector([1, 2.5, -3], 3) == (1.0, 2.5, -3.0)


def test_check_texts_rejects_empty_and_non_string_inputs() -> None:
    check_texts([])  # an empty list is valid
    for bad in (["ok", ""], ["  \n"], [None], "single string"):
        with pytest.raises((ValueError, TypeError)):
            check_texts(bad)  # type: ignore[arg-type]


# --- Voyage adapter (no network: `send` is injected) ---------------------------------------------


class Transport:
    """Records requests and replies with a scripted (status, body)."""

    def __init__(self, dims: int = 3, model: str = "voyage-test") -> None:
        self.dims, self.model = dims, model
        self.requests: list[tuple[str, dict, dict]] = []
        self.reply: tuple[int, bytes] | Exception | None = None

    def __call__(self, url, headers, body, timeout):
        payload = json.loads(body)
        self.requests.append((url, dict(headers), payload))
        if isinstance(self.reply, Exception):
            raise self.reply
        if self.reply is not None:
            return self.reply
        data = [
            {"object": "embedding", "index": i, "embedding": [float(i)] * self.dims}
            for i in range(len(payload["input"]))
        ]
        return 200, json.dumps({"data": data, "model": self.model}).encode()


def voyage(transport: Transport, dims: int = 3) -> VoyageEmbeddingClient:
    return VoyageEmbeddingClient(
        api_key=SecretStr("test-key-not-real"),
        model_id="voyage-test",
        dimensions=dims,
        send=transport,
    )


def test_voyage_sends_the_documented_request() -> None:
    t = Transport()
    vectors = voyage(t).embed_documents(["a", "b"])
    assert vectors == [(0.0,) * 3, (1.0,) * 3]
    url, headers, payload = t.requests[0]
    assert url == ENDPOINT
    assert headers["Authorization"] == "Bearer test-key-not-real"
    assert payload == {
        "input": ["a", "b"],
        "model": "voyage-test",
        "input_type": "document",
        "output_dimension": 3,
        "truncation": False,
    }


def test_voyage_query_uses_query_input_type() -> None:
    t = Transport()
    voyage(t).embed_query("q")
    assert t.requests[0][2]["input_type"] == "query"


def test_voyage_empty_input_makes_no_request() -> None:
    t = Transport()
    assert voyage(t).embed_documents([]) == []
    assert t.requests == []


def test_voyage_splits_large_inputs_into_batches_and_keeps_order() -> None:
    t = Transport()
    texts = [f"t{i}" for i in range(MAX_BATCH * 2 + 1)]
    assert len(voyage(t).embed_documents(texts)) == len(texts)
    assert [len(r[2]["input"]) for r in t.requests] == [MAX_BATCH, MAX_BATCH, 1]


def test_voyage_reorders_by_index() -> None:
    t = Transport()
    body = {
        "model": "voyage-test",
        "data": [
            {"index": 1, "embedding": [1.0, 1.0, 1.0]},
            {"index": 0, "embedding": [0.0, 0.0, 0.0]},
        ],
    }
    t.reply = (200, json.dumps(body).encode())
    assert voyage(t).embed_documents(["a", "b"]) == [(0.0,) * 3, (1.0,) * 3]


def test_voyage_http_errors_are_provider_errors_without_the_key_or_text() -> None:
    for status in (401, 429, 500):
        t = Transport()
        t.reply = (status, b'{"detail": "secret text test-key-not-real"}')
        with pytest.raises(EmbeddingProviderError, match=str(status)) as info:
            voyage(t).embed_documents(["private text"])
        assert "test-key-not-real" not in str(info.value)
        assert "private text" not in str(info.value)


@pytest.mark.parametrize("exc", [TimeoutError("slow"), ConnectionError("down"), OSError("x")])
def test_voyage_network_failures_are_provider_errors(exc) -> None:
    t = Transport()
    t.reply = exc
    with pytest.raises(EmbeddingProviderError):
        voyage(t).embed_documents(["a"])


def good(**overrides) -> bytes:
    body = {"model": "voyage-test", "data": [{"index": 0, "embedding": [1.0, 2.0, 3.0]}]}
    body.update(overrides)
    return json.dumps(body).encode()


@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        b"[]",
        b'{"model": "voyage-test"}',  # no data
        good(data=[]),  # wrong count
        good(model="another-model"),
        good(data=[{"index": 0, "embedding": [1.0, 2.0]}]),  # wrong dimensions
        good(data=[{"index": 0, "embedding": [1.0, 2.0, "x"]}]),
        good(data=[{"index": 5, "embedding": [1.0, 2.0, 3.0]}]),  # index out of range
        good(data=[{"embedding": [1.0, 2.0, 3.0]}]),  # no index
        b'{"model": "voyage-test", "data": [{"index": 0, "embedding": [1, 2, NaN]}]}',
    ],
)
def test_voyage_malformed_responses_are_response_errors(raw: bytes) -> None:
    t = Transport()
    t.reply = (200, raw)
    with pytest.raises(EmbeddingResponseError):
        voyage(t).embed_documents(["a"])


def test_voyage_repeated_index_is_rejected() -> None:
    t = Transport()
    item = {"index": 0, "embedding": [1.0, 2.0, 3.0]}
    t.reply = (200, good(data=[item, item]))
    with pytest.raises(EmbeddingResponseError, match="repeated"):
        voyage(t).embed_documents(["a", "b"])


def test_from_env_requires_the_key_and_never_defaults_it() -> None:
    with pytest.raises(EmbeddingProviderError, match="VOYAGE_API_KEY"):
        VoyageEmbeddingClient.from_env(model_id="m", dimensions=3, environ={})
    with pytest.raises(EmbeddingProviderError):
        VoyageEmbeddingClient.from_env(model_id="m", dimensions=3, environ={"VOYAGE_API_KEY": " "})
    client = VoyageEmbeddingClient.from_env(
        model_id="m", dimensions=3, environ={"VOYAGE_API_KEY": "k"}
    )
    assert "k" not in repr(client._api_key)  # SecretStr hides it


def test_constructor_requires_explicit_model_and_dimensions() -> None:
    with pytest.raises(ValueError):
        VoyageEmbeddingClient(api_key=SecretStr("k"), model_id="", dimensions=3)
    with pytest.raises(ValueError):
        VoyageEmbeddingClient(api_key=SecretStr("k"), model_id="m", dimensions=0)


# --- cache: hits, misses, revisions --------------------------------------------------------------


def test_first_run_misses_then_second_run_hits_without_calling_the_provider(tmp_path: Path) -> None:
    client = FakeEmbeddingClient()
    cache = EmbeddingCache(tmp_path, client)
    first = cache.embed_chunks(chunks())
    assert (first.cache_hits, first.cache_misses, first.cache_invalid) == (0, 3, 0)
    assert len(client.calls) == 1 and len(client.calls[0]) == 3  # one batch

    second = EmbeddingCache(tmp_path, client).embed_chunks(chunks())  # fresh object, same disk
    assert (second.cache_hits, second.cache_misses) == (3, 0)
    assert len(client.calls) == 1
    assert second.vectors == first.vectors


def test_edit_recomputes_only_the_edited_chunk(tmp_path: Path) -> None:
    client = FakeEmbeddingClient()
    cache = EmbeddingCache(tmp_path, client)
    cache.embed_chunks(chunks())
    edited = cache.embed_chunks(chunks(BODY.replace("Second body.", "Second body, revised.")))
    assert (edited.cache_hits, edited.cache_misses) == (2, 1)
    assert len(client.calls[-1]) == 1 and "revised" in client.calls[-1][0]


def test_version_only_change_is_all_hits(tmp_path: Path) -> None:
    client = FakeEmbeddingClient()
    cache = EmbeddingCache(tmp_path, client)
    cache.embed_chunks(chunks(version=1))
    bumped = cache.embed_chunks(chunks(version=2))
    assert (bumped.cache_hits, bumped.cache_misses) == (3, 0)
    assert len(client.calls) == 1


def test_title_change_is_a_miss_because_the_title_is_embedded(tmp_path: Path) -> None:
    client = FakeEmbeddingClient()
    cache = EmbeddingCache(tmp_path, client)
    cache.embed_chunks(chunks())
    assert cache.embed_chunks(chunks(title="New title")).cache_misses == 3


def test_identical_chunk_texts_are_embedded_once(tmp_path: Path) -> None:
    client = FakeEmbeddingClient()
    same = chunks("## A\n\nsame\n") + chunks("## A\n\nsame\n")
    result = EmbeddingCache(tmp_path, client).embed_chunks(same)
    assert result.cache_misses == 1 and len(client.calls[0]) == 1
    assert result.vectors[0] == result.vectors[1]


def test_repeated_cached_chunks_count_as_one_hit(tmp_path: Path) -> None:
    client = FakeEmbeddingClient()
    cache = EmbeddingCache(tmp_path, client)
    one = chunks(SAME)
    cache.embed_chunks(one)
    result = cache.embed_chunks(one * 3)
    assert (result.cache_hits, result.cache_misses, len(result.vectors)) == (1, 0, 3)


def test_empty_chunk_list_is_a_valid_empty_result(tmp_path: Path) -> None:
    client = FakeEmbeddingClient()
    result = EmbeddingCache(tmp_path, client).embed_chunks([])
    assert result.vectors == () and client.calls == []


def test_a_different_model_never_reuses_another_models_vectors(tmp_path: Path) -> None:
    a, b = FakeEmbeddingClient("model-a"), FakeEmbeddingClient("model-b")
    EmbeddingCache(tmp_path, a).embed_chunks(chunks())
    result = EmbeddingCache(tmp_path, b).embed_chunks(chunks())
    assert result.cache_hits == 0 and len(b.calls) == 1


def test_a_different_dimension_is_a_miss_with_its_own_files(tmp_path: Path) -> None:
    narrow = FakeEmbeddingClient(dimensions=8)
    EmbeddingCache(tmp_path, narrow).embed_chunks(chunks())
    wider = FakeEmbeddingClient(dimensions=16)
    result = EmbeddingCache(tmp_path, wider).embed_chunks(chunks())
    assert (result.cache_hits, result.cache_misses) == (0, 3)
    assert all(len(v) == 16 for v in result.vectors)
    again = EmbeddingCache(tmp_path, narrow).embed_chunks(chunks())  # first config not overwritten
    assert (again.cache_hits, again.cache_misses) == (3, 0)


def test_a_different_provider_with_the_same_model_id_is_isolated(tmp_path: Path) -> None:
    first, other = FakeEmbeddingClient("shared-name"), FakeEmbeddingClient("shared-name")
    other.provider = "other-provider"
    EmbeddingCache(tmp_path, first).embed_chunks(chunks())
    result = EmbeddingCache(tmp_path, other).embed_chunks(chunks())
    assert (result.cache_hits, result.cache_misses, result.cache_invalid) == (0, 3, 0)
    assert len({p.parent for p in tmp_path.rglob("*.json")}) == 2
    assert EmbeddingCache(tmp_path, first).embed_chunks(chunks()).cache_hits == 3


def test_a_file_copied_between_configurations_is_rejected(tmp_path: Path) -> None:
    a, b = FakeEmbeddingClient(dimensions=8), FakeEmbeddingClient(dimensions=16)
    EmbeddingCache(tmp_path, a).embed_chunks(chunks())
    EmbeddingCache(tmp_path, b).embed_chunks(chunks()[:1])
    src = next(p for p in tmp_path.rglob("d8/*.json"))
    dst = next(p for p in tmp_path.rglob("d16/*.json"))
    dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")  # 8-dim entry in 16-dim dir
    result = EmbeddingCache(tmp_path, b).embed_chunks(chunks()[:1])
    assert (result.cache_invalid, len(result.vectors[0])) == (1, 16)


def test_only_document_vectors_are_cached_and_queries_never_touch_the_cache(tmp_path: Path) -> None:
    client = FakeEmbeddingClient()
    cache = EmbeddingCache(tmp_path, client)
    one = chunks()[:1]
    result = cache.embed_chunks(one)
    assert client.query_calls == []  # chunks are embedded as documents only
    assert result.vectors[0] == client.embed_documents([one[0].embedding_text])[0]
    query = client.embed_query(one[0].embedding_text)  # same text as a query: another vector
    assert query != result.vectors[0]
    assert len(entry_files(tmp_path)) == 1  # embedding a query wrote nothing
    stored = json.loads(entry_files(tmp_path)[0].read_text(encoding="utf-8"))
    assert stored["input_type"] == "document"


# --- cache: failures and corruption --------------------------------------------------------------


def entry_files(tmp_path: Path) -> list[Path]:
    return sorted(tmp_path.rglob("*.json"))


def test_provider_failure_raises_and_caches_nothing(tmp_path: Path) -> None:
    client = FakeEmbeddingClient()
    client.fail_with = boom()
    with pytest.raises(EmbeddingProviderError):
        EmbeddingCache(tmp_path, client).embed_chunks(chunks())
    assert entry_files(tmp_path) == []


@pytest.mark.parametrize(
    "bad",
    [
        [(0.0,) * 8],  # too few vectors
        [(0.0,) * 8] * 4,  # too many
        [(0.0,) * 8, (0.0,) * 8, (0.0,) * 7],  # one wrong dimension
        [(0.0,) * 8, (0.0,) * 8, (float("nan"),) * 8],
    ],
)
def test_bad_provider_answers_cache_nothing_not_even_the_good_vectors(tmp_path: Path, bad) -> None:
    client = FakeEmbeddingClient()
    client.override = bad
    with pytest.raises(EmbeddingResponseError):
        EmbeddingCache(tmp_path, client).embed_chunks(chunks())
    assert entry_files(tmp_path) == []


def test_failure_after_partial_success_keeps_earlier_cache_entries(tmp_path: Path) -> None:
    client = FakeEmbeddingClient()
    cache = EmbeddingCache(tmp_path, client)
    cache.embed_chunks(chunks())
    client.fail_with = boom()
    with pytest.raises(EmbeddingProviderError):  # one new chunk fails, old ones are still valid
        cache.embed_chunks(chunks(BODY + "\n## Four\n\nFourth.\n"))
    assert len(entry_files(tmp_path)) == 3


def corrupt_one(tmp_path: Path, transform) -> Path:
    path = entry_files(tmp_path)[0]
    path.write_text(transform(path.read_text(encoding="utf-8")), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "transform",
    [
        lambda t: t[: len(t) // 2],  # truncated file
        lambda t: "",  # empty file
        lambda t: "not json",
        lambda t: json.dumps({"vector": [1.0]}),  # missing fields
        lambda t: t.replace('"provider": "fake"', '"provider": "other"'),
        lambda t: t.replace('"model_id": "fake-hash-embedding"', '"model_id": "elsewhere"'),
        lambda t: t.replace('"dimensions": 8', '"dimensions": 9'),
        lambda t: t.replace('"input_type": "document"', '"input_type": "query"'),
        lambda t: t.replace('"schema_version": 2', '"schema_version": 3'),
        lambda t: json.dumps({**json.loads(t), "content_sha256": "0" * 64}),
        lambda t: json.dumps({**json.loads(t), "vector": json.loads(t)["vector"][:-1]}),
        lambda t: t.replace(t[t.index("[") + 1 : t.index(",")], "NaN"),
        lambda t: json.dumps({**json.loads(t), "extra": 1}),
    ],
)
def test_corrupted_entries_are_recomputed_and_repaired(tmp_path: Path, transform) -> None:
    client = FakeEmbeddingClient()
    original = EmbeddingCache(tmp_path, client).embed_chunks(chunks())
    path = corrupt_one(tmp_path, transform)
    repaired = EmbeddingCache(tmp_path, client).embed_chunks(chunks())
    assert (repaired.cache_hits, repaired.cache_misses, repaired.cache_invalid) == (2, 1, 1)
    assert repaired.vectors == original.vectors
    again = EmbeddingCache(tmp_path, client).embed_chunks(chunks())
    assert (again.cache_hits, again.cache_invalid) == (3, 0), path.name


def test_writes_leave_no_temp_files_and_use_one_file_per_hash(tmp_path: Path) -> None:
    EmbeddingCache(tmp_path, FakeEmbeddingClient()).embed_chunks(chunks())
    names = [p.name for p in tmp_path.rglob("*") if p.is_file()]
    assert len(names) == 3 and all(n.endswith(".json") and not n.startswith(".") for n in names)


def test_unsafe_model_ids_stay_inside_the_cache_directory(tmp_path: Path) -> None:
    client = FakeEmbeddingClient(model_id="../../evil/model")
    EmbeddingCache(tmp_path, client).embed_chunks(chunks())
    root = tmp_path.resolve()
    files = list(root.rglob("*.json"))
    assert len(files) == 3 and all(root in p.resolve().parents for p in files)
    assert not (root.parent / "evil").exists()


def test_cache_rejects_non_hash_keys(tmp_path: Path) -> None:
    cache = EmbeddingCache(tmp_path, FakeEmbeddingClient())
    for bad in ("../x", "abc", "G" * 64):
        with pytest.raises(ValueError):
            cache.get(bad)


def test_cache_write_rejects_bad_vectors(tmp_path: Path) -> None:
    cache = EmbeddingCache(tmp_path, FakeEmbeddingClient())
    with pytest.raises(EmbeddingResponseError):
        cache.put("a" * 64, (float("nan"),) * 8)
    assert entry_files(tmp_path) == []


# --- safety rails --------------------------------------------------------------------------------


def test_cache_directory_and_env_files_are_gitignored() -> None:
    root = Path(__file__).resolve().parents[2]
    lines = (root / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".cache/" in lines and ".env" in lines


def test_ci_workflow_has_no_voyage_key() -> None:
    root = Path(__file__).resolve().parents[2]
    text = (root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "VOYAGE" not in text


# --- origin: fake vectors can never become real-provider cache entries ---------------------------


class ClaimsToBeVoyage(FakeEmbeddingClient):
    """Test-only: a fake that uses the real provider's name, model and dimensions."""

    provider = "voyage"

    def __init__(self) -> None:
        super().__init__(model_id="voyage-4-lite", dimensions=8)


class DeclaresProviderOrigin(ClaimsToBeVoyage):
    origin = "provider"  # only the real adapter declares this in production code


def test_only_the_voyage_adapter_declares_a_provider_origin() -> None:
    from agenttrace.rag.budget import EmbeddingMeter
    from agenttrace.rag.cache import origin_of

    real = VoyageEmbeddingClient(api_key=SecretStr("k"), model_id="voyage-4-lite", dimensions=8)
    assert real.origin == "provider" and origin_of(real) == "provider"
    assert origin_of(FakeEmbeddingClient()) == "unverified"
    assert origin_of(ClaimsToBeVoyage()) == "unverified"  # the name alone proves nothing
    meter = EmbeddingMeter(
        provider="voyage", model="voyage-4-lite", price=PRICE_FOR_TESTS, cap_usd=Decimal(1)
    )
    assert origin_of(MeteredEmbeddingClient(real, meter)) == "provider"  # passed through
    assert origin_of(MeteredEmbeddingClient(ClaimsToBeVoyage(), meter)) == "unverified"


def test_a_fake_claiming_to_be_voyage_never_writes_to_the_real_provider_area(
    tmp_path: Path,
) -> None:
    EmbeddingCache(tmp_path, ClaimsToBeVoyage()).embed_chunks(chunks())
    files = list(tmp_path.rglob("*.json"))
    assert len(files) == 3
    assert all(p.relative_to(tmp_path).parts[0] == "unverified" for p in files)
    assert not (tmp_path / "voyage").exists()  # the real area was never even created
    assert all(json.loads(p.read_text(encoding="utf-8"))["origin"] == "unverified" for p in files)


def test_a_provider_origin_client_never_reads_unverified_vectors(tmp_path: Path) -> None:
    EmbeddingCache(tmp_path, ClaimsToBeVoyage()).embed_chunks(chunks())  # fakes, labeled voyage
    real_like = DeclaresProviderOrigin()
    result = EmbeddingCache(tmp_path, real_like).embed_chunks(chunks())
    assert (result.cache_hits, result.cache_misses) == (0, 3)  # nothing was reused
    assert len(real_like.calls) == 1  # it embedded for itself
    areas = {p.relative_to(tmp_path).parts[0] for p in tmp_path.rglob("*.json")}
    assert areas == {"unverified", "voyage"}  # two separate areas, each with its own entries


def test_unverified_vectors_copied_into_the_provider_area_are_rejected(tmp_path: Path) -> None:
    """Even a file placed by hand where a real entry would live is checked against its origin."""
    EmbeddingCache(tmp_path, ClaimsToBeVoyage()).embed_chunks(chunks())
    real_like = DeclaresProviderOrigin()
    EmbeddingCache(tmp_path, real_like).embed_chunks(chunks()[:1])  # creates the provider area
    target = next((tmp_path / "voyage").rglob("*.json"))
    donor = next(p for p in (tmp_path / "unverified").rglob("*.json") if p.name == target.name)
    target.write_text(donor.read_text(encoding="utf-8"), encoding="utf-8")  # origin "unverified"
    result = EmbeddingCache(tmp_path, DeclaresProviderOrigin()).embed_chunks(chunks()[:1])
    assert (result.cache_hits, result.cache_invalid) == (0, 1)


def test_a_provider_entry_cannot_be_read_by_an_unverified_client(tmp_path: Path) -> None:
    EmbeddingCache(tmp_path, DeclaresProviderOrigin()).embed_chunks(chunks())
    fake = ClaimsToBeVoyage()
    result = EmbeddingCache(tmp_path, fake).embed_chunks(chunks())
    assert result.cache_hits == 0 and len(fake.calls) == 1


def test_old_schema_entries_without_an_origin_are_not_trusted(tmp_path: Path) -> None:
    client = DeclaresProviderOrigin()
    EmbeddingCache(tmp_path, client).embed_chunks(chunks())
    for path in tmp_path.rglob("*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        data.pop("origin")
        data["schema_version"] = 1  # an M2.2-era entry: labels only, no origin
        path.write_text(json.dumps(data), encoding="utf-8")
    result = EmbeddingCache(tmp_path, client).embed_chunks(chunks())
    assert (result.cache_hits, result.cache_invalid) == (0, 3)
