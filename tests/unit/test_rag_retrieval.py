"""Exact cosine retrieval: known vectors, ranking, filtering, provenance, failure kinds."""

import math
from pathlib import Path

import numpy as np
import pytest
from fake_embeddings import FakeEmbeddingClient, boom

from agenttrace.rag import (
    Chunk,
    Document,
    EmbeddingCache,
    EmbeddingProviderError,
    EmbeddingResponseError,
    RetrievalError,
    Vector,
    VectorIndex,
    chunk_document,
    corpus_sha256,
)
from shopdesk.knowledge import load_policy_chunks


class KnownVectorClient(FakeEmbeddingClient):
    """Fake client with hand-chosen vectors: chunk text -> vector, query text -> vector."""

    def __init__(self, dims: int = 2, **kw) -> None:
        super().__init__(dimensions=dims, **kw)
        self.docs: dict[str, Vector] = {}
        self.queries: dict[str, Vector] = {}

    def embed_documents(self, texts):
        self.calls.append(list(texts))
        if self.fail_with:
            raise self.fail_with
        return [self.docs[t] for t in texts]

    def embed_query(self, text):
        self.query_calls.append(text)
        if self.fail_with:
            raise self.fail_with
        return self.queries[text]


def make_chunks(names: list[str]) -> list[Chunk]:
    """One single-section document per name; the chunk id is `<name>#intro`."""
    return [
        chunk_document(Document(doc_id=n, version=3, title=f"Title {n}", body=f"Body of {n}."))[0]
        for n in names
    ]


def make_index(
    tmp_path: Path, vectors: dict[str, Vector], dims: int = 2
) -> tuple[VectorIndex, KnownVectorClient, list[Chunk]]:
    chunks = make_chunks(list(vectors))
    client = KnownVectorClient(dims)
    client.docs = {c.embedding_text: vectors[c.doc_id] for c in chunks}
    client.queries = {}
    index = VectorIndex.build(chunks, client, EmbeddingCache(tmp_path, client))
    return index, client, chunks


def ids(result) -> list[str]:
    return [h.chunk_id for h in result.hits]


VECTORS = {"east": (1.0, 0.0), "north": (0.0, 1.0), "diag": (1.0, 1.0), "west": (-1.0, 0.0)}


# --- numbers ----------------------------------------------------------------------------------


def test_cosine_scores_and_ranking_match_hand_computed_values(tmp_path: Path) -> None:
    index, client, _ = make_index(tmp_path, VECTORS)
    client.queries["q"] = (1.0, 0.0)
    result = index.search("q", top_k=10)
    got = {h.doc_id: h.score for h in result.hits}
    assert got["east"] == pytest.approx(1.0)
    assert got["diag"] == pytest.approx(math.sqrt(0.5))
    assert got["north"] == pytest.approx(0.0)
    assert got["west"] == pytest.approx(-1.0)
    assert [h.doc_id for h in result.hits] == ["east", "diag", "north", "west"]
    assert [h.rank for h in result.hits] == [1, 2, 3, 4]


def test_scores_ignore_vector_length(tmp_path: Path) -> None:
    index, client, _ = make_index(tmp_path, {"short": (1.0, 0.0), "long": (50.0, 0.0)})
    client.queries["q"] = (0.001, 0.0)
    assert [h.score for h in index.search("q", top_k=5).hits] == [1.0, 1.0]


def test_scores_never_exceed_one_through_float_error(tmp_path: Path) -> None:
    v = (0.1, 0.2, 0.3)
    index, client, _ = make_index(tmp_path, {"a": v}, dims=3)
    client.queries["q"] = v
    assert index.search("q", top_k=1).hits[0].score <= 1.0


# --- top_k and threshold -----------------------------------------------------------------------


def test_top_k_limits_results_and_larger_k_returns_everything(tmp_path: Path) -> None:
    index, client, _ = make_index(tmp_path, VECTORS)
    client.queries["q"] = (1.0, 0.0)
    assert [h.doc_id for h in index.search("q", top_k=2).hits] == ["east", "diag"]
    assert len(index.search("q", top_k=100).hits) == 4


@pytest.mark.parametrize("bad", [0, -1, True, 1.5, "3", None])
def test_invalid_top_k_is_rejected(tmp_path: Path, bad) -> None:
    index, client, _ = make_index(tmp_path, VECTORS)
    client.queries["q"] = (1.0, 0.0)
    with pytest.raises(ValueError, match="top_k"):
        index.search("q", top_k=bad)


def test_min_score_filters_and_is_inclusive(tmp_path: Path) -> None:
    index, client, _ = make_index(tmp_path, VECTORS)
    client.queries["q"] = (1.0, 0.0)
    assert [h.doc_id for h in index.search("q", top_k=10, min_score=0.5).hits] == ["east", "diag"]
    assert [h.doc_id for h in index.search("q", top_k=10, min_score=1.0).hits] == ["east"]
    assert len(index.search("q", top_k=10, min_score=-1.0).hits) == 4  # negative cosine is valid


def test_threshold_applies_before_top_k(tmp_path: Path) -> None:
    index, client, _ = make_index(tmp_path, VECTORS)
    client.queries["q"] = (1.0, 0.0)
    result = index.search("q", top_k=3, min_score=0.5)
    assert [h.doc_id for h in result.hits] == ["east", "diag"]  # not padded to k


def test_threshold_excluding_everything_is_a_successful_empty_result(tmp_path: Path) -> None:
    index, client, chunks = make_index(tmp_path, {"north": (0.0, 1.0), "west": (-1.0, 0.0)})
    client.queries["q"] = (1.0, 0.0)
    result = index.search("q", top_k=5, min_score=0.9)
    assert result.hits == () and result.chunks_scored == len(chunks)
    assert result.min_score == 0.9
    # An empty result still says exactly what was searched and how.
    assert (result.query, result.top_k) == ("q", 5)
    assert (result.provider, result.model_id, result.dimensions) == ("fake", client.model_id, 2)
    assert result.corpus_sha256 == index.corpus_sha256 == corpus_sha256(chunks)


@pytest.mark.parametrize("bad", [70, 1.01, -1.01, math.nan, math.inf, "0.5", True])
def test_min_score_must_be_a_cosine_value(tmp_path: Path, bad) -> None:
    index, client, _ = make_index(tmp_path, VECTORS)
    client.queries["q"] = (1.0, 0.0)
    with pytest.raises(ValueError, match="min_score"):
        index.search("q", top_k=1, min_score=bad)


# --- ties and determinism ----------------------------------------------------------------------


def test_equal_scores_are_ordered_by_chunk_id_whatever_the_build_order(tmp_path: Path) -> None:
    for order in (["b", "c", "a"], ["a", "b", "c"], ["c", "a", "b"]):
        index, client, _ = make_index(tmp_path / "-".join(order), {n: (1.0, 1.0) for n in order})
        client.queries["q"] = (1.0, 0.0)
        assert ids(index.search("q", top_k=3)) == ["a#intro", "b#intro", "c#intro"]


def test_float_noise_does_not_break_the_chunk_id_tie_rule(tmp_path: Path) -> None:
    # Same direction, different lengths: the raw dot products can differ in the last bits.
    vectors = {"b": (0.1, 0.3), "a": (0.7, 2.1), "c": (0.00013, 0.00039)}
    index, client, _ = make_index(tmp_path, vectors)
    client.queries["q"] = (0.3, 0.7)
    result = index.search("q", top_k=3)
    assert len({h.score for h in result.hits}) == 1
    assert ids(result) == ["a#intro", "b#intro", "c#intro"]


def test_repeated_searches_give_identical_results(tmp_path: Path) -> None:
    index, client, _ = make_index(tmp_path, VECTORS)
    client.queries["q"] = (0.3, 0.9)
    assert index.search("q", top_k=3) == index.search("q", top_k=3)


# --- provenance --------------------------------------------------------------------------------


def test_hits_carry_full_provenance_and_the_source_text(tmp_path: Path) -> None:
    index, client, chunks = make_index(tmp_path, VECTORS)
    client.queries["q"] = (1.0, 0.0)
    result = index.search("q", top_k=1)
    hit, chunk = result.hits[0], next(c for c in chunks if c.doc_id == "east")
    assert (hit.chunk_id, hit.doc_id, hit.doc_version) == ("east#intro", "east", 3)
    assert hit.heading_path == () and hit.content_sha256 == chunk.content_sha256
    assert hit.chunk == chunk and hit.chunk.text == "Body of east."
    assert (result.provider, result.model_id, result.dimensions) == ("fake", client.model_id, 2)
    assert result.corpus_sha256 == index.corpus_sha256 and result.query == "q"


def test_result_describes_the_request(tmp_path: Path) -> None:
    index, client, _ = make_index(tmp_path, VECTORS)
    client.queries["q"] = (1.0, 0.0)
    result = index.search("q", top_k=2, min_score=0.1)
    assert (result.top_k, result.min_score, result.chunks_scored) == (2, 0.1, 4)


# --- failures are not empty results --------------------------------------------------------------


def test_empty_corpus_is_an_error_not_an_empty_index(tmp_path: Path) -> None:
    client = KnownVectorClient()
    with pytest.raises(RetrievalError, match="no chunks"):
        VectorIndex.build([], client, EmbeddingCache(tmp_path, client))


def test_duplicate_chunk_ids_are_rejected(tmp_path: Path) -> None:
    chunks = make_chunks(["a", "a"])
    client = KnownVectorClient()
    client.docs = {chunks[0].embedding_text: (1.0, 0.0)}
    with pytest.raises(RetrievalError, match="duplicate chunk ids"):
        VectorIndex.build(chunks, client, EmbeddingCache(tmp_path, client))
    assert client.calls == []  # rejected before any provider call


def test_zero_document_vector_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(RetrievalError, match="zero"):
        make_index(tmp_path, {"a": (1.0, 0.0), "zero": (0.0, 0.0)})


def test_zero_query_vector_is_an_error_not_a_zero_score(tmp_path: Path) -> None:
    index, client, _ = make_index(tmp_path, VECTORS)
    client.queries["q"] = (0.0, 0.0)
    with pytest.raises(RetrievalError, match="zero"):
        index.search("q", top_k=3)


@pytest.mark.parametrize("bad", [(1.0,), (1.0, 2.0, 3.0), (math.nan, 1.0), (math.inf, 1.0)])
def test_bad_query_vectors_are_response_errors(tmp_path: Path, bad) -> None:
    index, client, _ = make_index(tmp_path, VECTORS)
    client.queries["q"] = bad
    with pytest.raises(EmbeddingResponseError):
        index.search("q", top_k=3)


def test_provider_failure_while_building_propagates(tmp_path: Path) -> None:
    client = KnownVectorClient()
    client.fail_with = boom()
    with pytest.raises(EmbeddingProviderError):
        VectorIndex.build(make_chunks(["a"]), client, EmbeddingCache(tmp_path, client))


def test_provider_failure_on_the_query_propagates_not_empty(tmp_path: Path) -> None:
    index, client, _ = make_index(tmp_path, VECTORS)
    client.fail_with = boom()
    with pytest.raises(EmbeddingProviderError):
        index.search("q", top_k=3)


@pytest.mark.parametrize("query", ["", "   ", "\n\t"])
def test_blank_queries_are_rejected_before_any_provider_call(tmp_path: Path, query: str) -> None:
    index, client, _ = make_index(tmp_path, VECTORS)
    with pytest.raises(ValueError):
        index.search(query, top_k=3)
    assert client.query_calls == []


def test_invalid_arguments_do_not_spend_a_query_embedding(tmp_path: Path) -> None:
    index, client, _ = make_index(tmp_path, VECTORS)
    with pytest.raises(ValueError):
        index.search("q", top_k=0)
    with pytest.raises(ValueError):
        index.search("q", top_k=1, min_score=5)
    assert client.query_calls == []


# --- corpus identity ---------------------------------------------------------------------------


def test_index_fingerprint_ignores_chunk_order_and_ranking_is_unchanged(tmp_path: Path) -> None:
    forward, client, chunks = make_index(tmp_path / "f", VECTORS)
    reverse_client = KnownVectorClient()
    reverse_client.docs = dict(client.docs)
    reverse_client.queries["q"] = client.queries["q"] = (0.4, 0.9)
    backwards = VectorIndex.build(
        chunks[::-1], reverse_client, EmbeddingCache(tmp_path / "r", reverse_client)
    )
    assert backwards.corpus_sha256 == forward.corpus_sha256
    assert backwards.search("q", top_k=4).hits == forward.search("q", top_k=4).hits


def test_index_fingerprint_changes_with_document_version_and_text(tmp_path: Path) -> None:
    base, _, chunks = make_index(tmp_path / "a", VECTORS)
    bumped = [c.model_copy(update={"doc_version": c.doc_version + 1}) for c in chunks]
    client = KnownVectorClient()
    client.docs = {c.embedding_text: VECTORS[c.doc_id] for c in bumped}
    rebuilt = VectorIndex.build(bumped, client, EmbeddingCache(tmp_path / "b", client))
    assert rebuilt.corpus_sha256 != base.corpus_sha256  # same text, newer document version
    edited = chunks[:1] + [c.model_copy(update={"text": "changed"}) for c in chunks[1:2]]
    client.docs = {c.embedding_text: (1.0, 0.0) for c in edited}
    assert VectorIndex.build(
        edited, client, EmbeddingCache(tmp_path / "c", client)
    ).corpus_sha256 != (base.corpus_sha256)


# --- reuse and isolation -------------------------------------------------------------------------


def test_searching_never_re_embeds_documents(tmp_path: Path) -> None:
    index, client, _ = make_index(tmp_path, VECTORS)
    client.queries.update({"q1": (1.0, 0.0), "q2": (0.0, 1.0)})
    index.search("q1", top_k=2)
    index.search("q2", top_k=2)
    index.search("q1", top_k=2)
    assert len(client.calls) == 1  # the one build call
    assert client.query_calls == ["q1", "q2", "q1"]  # queries are embedded per search


def test_a_second_index_from_the_same_cache_makes_no_provider_call(tmp_path: Path) -> None:
    first, client, chunks = make_index(tmp_path, VECTORS)
    again = VectorIndex.build(chunks, client, EmbeddingCache(tmp_path, client))
    assert len(client.calls) == 1
    assert (again.cache_hits, again.cache_misses) == (4, 0)
    assert (first.cache_hits, first.cache_misses) == (0, 4)
    assert again.corpus_sha256 == first.corpus_sha256


def test_indexes_with_different_models_stay_separate(tmp_path: Path) -> None:
    chunks = make_chunks(["a", "b"])

    def build(model: str, vectors: tuple[Vector, Vector]):
        client = KnownVectorClient(model_id=model)
        client.docs = {c.embedding_text: v for c, v in zip(chunks, vectors, strict=True)}
        client.queries["q"] = (1.0, 0.0)
        return VectorIndex.build(chunks, client, EmbeddingCache(tmp_path, client)), client

    one, _ = build("model-one", ((1.0, 0.0), (0.0, 1.0)))
    two, c2 = build("model-two", ((0.0, 1.0), (1.0, 0.0)))
    assert c2.calls  # model-two did not reuse model-one's cached vectors
    assert ids(one.search("q", top_k=1)) == ["a#intro"]
    assert ids(two.search("q", top_k=1)) == ["b#intro"]
    assert (one.model_id, two.model_id) == ("model-one", "model-two")


def test_the_index_matrix_is_read_only(tmp_path: Path) -> None:
    index, _, _ = make_index(tmp_path, VECTORS)
    with pytest.raises(ValueError):
        index._unit[0, 0] = 5.0
    assert np.allclose(np.linalg.norm(index._unit, axis=1), 1.0)


# --- a small ShopDesk corpus (offline fake vectors: checks mechanics, not meaning) ---------------


def test_the_policy_corpus_builds_and_searches_deterministically(tmp_path: Path) -> None:
    chunks = load_policy_chunks()
    client = FakeEmbeddingClient(dimensions=16)
    index = VectorIndex.build(chunks, client, EmbeddingCache(tmp_path, client))
    query = chunks[3].embedding_text  # embedded as a query, so it is not an exact document match
    first = index.search(query, top_k=5)
    second = index.search(query, top_k=5)
    assert first == second and len(first.hits) == 5
    scores = [h.score for h in first.hits]
    assert scores == sorted(scores, reverse=True)
    assert {h.chunk_id for h in first.hits} <= {c.chunk_id for c in chunks}
    assert first.corpus_sha256 == index.corpus_sha256 and len(client.calls) == 1
