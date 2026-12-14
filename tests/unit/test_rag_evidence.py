"""Evidence selection: candidates vs supplied evidence, the budget, and record self-validation."""

from pathlib import Path

import pytest
from fake_embeddings import FakeEmbeddingClient
from pydantic import ValidationError

from agenttrace.rag import (
    Document,
    EmbeddingCache,
    RetrievalRecord,
    SearchResult,
    VectorIndex,
    chunk_document,
    select_evidence,
)


class MapClient(FakeEmbeddingClient):
    """Known vectors: chunk text -> vector; every query embeds to (1, 0)."""

    def __init__(self, docs: dict[str, tuple[float, float]]) -> None:
        super().__init__(dimensions=2)
        self.docs = docs

    def embed_documents(self, texts):
        self.calls.append(list(texts))
        return [self.docs[t] for t in texts]

    def embed_query(self, text):
        self.query_calls.append(text)
        return (1.0, 0.0)


def search(tmp_path: Path, sizes: dict[str, tuple[int, tuple[float, float]]]) -> SearchResult:
    """One single-section document per name, with a text of the given length and vector."""
    chunks = [
        chunk_document(Document(doc_id=n, version=2, title=n.upper(), body="x" * size))[0]
        for n, (size, _) in sizes.items()
    ]
    client = MapClient({c.embedding_text: sizes[c.doc_id][1] for c in chunks})
    index = VectorIndex.build(chunks, client, EmbeddingCache(tmp_path, client))
    return index.search("q", top_k=10)


# Ranked by cosine against (1, 0): a (1.0) > b (0.8) > c (0.6) > d (0.0).
RANKED = {
    "a": (100, (1.0, 0.0)),
    "b": (300, (0.8, 0.6)),
    "c": (50, (0.6, 0.8)),
    "d": (10, (0.0, 1.0)),
}


def test_everything_fits_and_supplied_text_is_the_whole_chunk(tmp_path: Path) -> None:
    result = search(tmp_path, RANKED)
    record = select_evidence(result, max_chars=10_000)
    assert [c.chunk_id for c in record.candidates] == ["a#intro", "b#intro", "c#intro", "d#intro"]
    assert all(c.supplied and c.omitted_reason is None for c in record.candidates)
    for hit, item in zip(result.hits, record.supplied, strict=True):
        assert item.text == hit.chunk.text  # never cut
        assert (item.rank, item.score, item.content_sha256) == (
            hit.rank,
            hit.score,
            hit.chunk.content_sha256,
        )
        assert (item.doc_id, item.doc_version, item.doc_title) == (
            hit.doc_id,
            2,
            hit.doc_id.upper(),
        )


def test_a_candidate_that_does_not_fit_is_omitted_and_later_ones_still_considered(
    tmp_path: Path,
) -> None:
    record = select_evidence(search(tmp_path, RANKED), max_chars=170)  # a(100) + c(50) + d(10)
    assert [(c.chunk_id, c.supplied, c.omitted_reason) for c in record.candidates] == [
        ("a#intro", True, None),
        ("b#intro", False, "exceeds_remaining_budget"),
        ("c#intro", True, None),
        ("d#intro", True, None),
    ]
    assert [s.chunk_id for s in record.supplied] == ["a#intro", "c#intro", "d#intro"]
    assert [s.rank for s in record.supplied] == [1, 3, 4]  # original ranks are kept


def test_budget_boundary_is_inclusive(tmp_path: Path) -> None:
    exact = select_evidence(search(tmp_path, RANKED), max_chars=460)
    assert len(exact.supplied) == 4
    short = select_evidence(search(tmp_path / "s", RANKED), max_chars=459)
    assert [c.supplied for c in short.candidates] == [True, True, True, False]


def test_nothing_fits_means_candidates_but_no_supplied_evidence(tmp_path: Path) -> None:
    record = select_evidence(search(tmp_path, {"big": (500, (1.0, 0.0))}), max_chars=499)
    assert len(record.candidates) == 1 and record.supplied == ()
    assert record.candidates[0].omitted_reason == "exceeds_remaining_budget"


def test_zero_hits_is_an_empty_record_with_full_metadata(tmp_path: Path) -> None:
    chunk = chunk_document(Document(doc_id="a", version=1, title="A", body="text"))[0]
    client = MapClient({chunk.embedding_text: (0.0, 1.0)})
    index = VectorIndex.build([chunk], client, EmbeddingCache(tmp_path, client))
    record = select_evidence(index.search("q", top_k=3, min_score=0.5), max_chars=100)
    assert record.candidates == () and record.supplied == ()
    assert (record.query, record.top_k, record.min_score, record.chunks_scored) == ("q", 3, 0.5, 1)
    assert (record.provider, record.model_id, record.dimensions) == ("fake", client.model_id, 2)
    assert record.corpus_sha256 == index.corpus_sha256


@pytest.mark.parametrize("bad", [0, -5, True, 1.5, "100"])
def test_max_chars_must_be_a_positive_integer(tmp_path: Path, bad) -> None:
    with pytest.raises(ValueError, match="max_chars"):
        select_evidence(search(tmp_path, RANKED), max_chars=bad)


def test_selection_is_deterministic(tmp_path: Path) -> None:
    result = search(tmp_path, RANKED)
    assert select_evidence(result, max_chars=170) == select_evidence(result, max_chars=170)


# --- a corrupted record cannot be built ----------------------------------------------------------


@pytest.fixture
def good(tmp_path: Path) -> dict:
    return select_evidence(search(tmp_path, RANKED), max_chars=170).model_dump(mode="json")


def corrupt(data: dict, change) -> dict:
    change(data)
    return data


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d["supplied"][0].update(chunk_id="b#intro"),  # supplied is not what was selected
        lambda d: d["supplied"][0].update(content_sha256="0" * 64),  # provenance mismatch
        lambda d: d["supplied"][0].update(doc_version=9),
        lambda d: d["supplied"][1].update(rank=2),
        lambda d: d["supplied"][0].update(score=0.5),
        lambda d: d["supplied"].pop(),  # a selected candidate is missing from supplied
        lambda d: d["supplied"].reverse(),  # not in rank order
        lambda d: d["candidates"][1].update(supplied=True, omitted_reason=None),  # claims b
        lambda d: d["candidates"][1].update(omitted_reason=None),  # omitted without a reason
        lambda d: d["candidates"][0].update(omitted_reason="exceeds_remaining_budget"),
        lambda d: d["candidates"][2].update(rank=7),  # ranks not 1..n
        lambda d: d["candidates"][3].update(score=0.99),  # scores increase with rank
        lambda d: d.update(min_score=0.5),  # a candidate below the threshold
        lambda d: d.update(max_chars=100),  # supplied text over budget
        lambda d: d.update(top_k=2),  # more candidates than top_k
        lambda d: d["supplied"][0].update(text=""),
    ],
)
def test_inconsistent_records_are_rejected(good: dict, change) -> None:
    RetrievalRecord.model_validate(good)  # the untouched record is valid
    with pytest.raises(ValidationError):
        RetrievalRecord.model_validate(corrupt(good, change))


def test_records_are_frozen(tmp_path: Path) -> None:
    record = select_evidence(search(tmp_path, RANKED), max_chars=170)
    with pytest.raises(ValidationError):
        record.query = "other"  # type: ignore[misc]
