"""Retrieval evidence: which candidates were found, and which of them a model actually received.

A search returns ranked *candidates*. Only some of them are *supplied* to the model, because the
context has a size budget. The two lists are kept apart so an evaluator never mistakes "the search
found it" for "the model saw it".

Selection policy (`select_evidence`), deterministic and bounded:
  * candidates are taken in rank order;
  * a candidate is supplied whole if its text fits in the remaining character budget;
  * otherwise it is omitted with reason `exceeds_remaining_budget`, and later (shorter) candidates
    are still considered. Text is never cut, so no passage is supplied with its meaning changed.
The budget counts the characters of the supplied chunk texts only (an approximation of context
size; titles, citations and JSON framing are not counted).

`RetrievalRecord` validates itself: a record whose supplied evidence does not match its selected
candidates, whose ranks or scores are out of order, or that exceeds its budget cannot be built.
"""

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agenttrace.rag.retrieval import SearchResult

OmissionReason = Literal["exceeds_remaining_budget"]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class RetrievedCandidate(_Frozen):
    """One ranked search hit (provenance only; its text is in `SuppliedEvidence` if supplied)."""

    rank: int = Field(ge=1)
    score: float = Field(ge=-1.0, le=1.0)
    chunk_id: str
    doc_id: str
    doc_version: int = Field(ge=1)
    heading_path: tuple[str, ...]
    content_sha256: str
    supplied: bool
    omitted_reason: OmissionReason | None = None

    @model_validator(mode="after")
    def _reason_iff_omitted(self) -> Self:
        if self.supplied != (self.omitted_reason is None):
            raise ValueError("a candidate has an omission reason exactly when it is not supplied")
        return self


class SuppliedEvidence(_Frozen):
    """A candidate whose exact text was included in what the model received."""

    rank: int = Field(ge=1)
    score: float = Field(ge=-1.0, le=1.0)
    chunk_id: str  # also the citation id
    doc_id: str
    doc_version: int = Field(ge=1)
    doc_title: str
    heading_path: tuple[str, ...]
    content_sha256: str
    text: str = Field(min_length=1)


def _identity(item: RetrievedCandidate | SuppliedEvidence) -> tuple[object, ...]:
    return (
        item.rank,
        item.score,
        item.chunk_id,
        item.doc_id,
        item.doc_version,
        item.heading_path,
        item.content_sha256,
    )


class RetrievalRecord(_Frozen):
    """One search: its settings, the embedding/corpus identity, candidates and supplied evidence."""

    query: str
    top_k: int = Field(ge=1)
    min_score: float | None
    max_chars: int = Field(ge=1)
    provider: str
    model_id: str
    dimensions: int = Field(ge=1)
    corpus_sha256: str
    chunks_scored: int = Field(ge=0)
    candidates: tuple[RetrievedCandidate, ...]
    supplied: tuple[SuppliedEvidence, ...]

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        cands = self.candidates
        if len(cands) > min(self.top_k, self.chunks_scored):
            raise ValueError("more candidates than top_k or than chunks scored")
        if [c.rank for c in cands] != list(range(1, len(cands) + 1)):
            raise ValueError("candidate ranks must be 1..n in order")
        if any(a.score < b.score for a, b in zip(cands, cands[1:], strict=False)):
            raise ValueError("candidate scores must not increase with rank")
        if self.min_score is not None and any(c.score < self.min_score for c in cands):
            raise ValueError("a candidate scores below min_score")
        selected = [_identity(c) for c in cands if c.supplied]
        if selected != [_identity(s) for s in self.supplied]:
            raise ValueError("supplied evidence must match the supplied candidates, in rank order")
        if sum(len(s.text) for s in self.supplied) > self.max_chars:
            raise ValueError("supplied evidence exceeds max_chars")
        return self


def select_evidence(result: SearchResult, *, max_chars: int) -> RetrievalRecord:
    """Choose which hits to supply, within `max_chars` of chunk text (see the module docstring)."""
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 1:
        raise ValueError("max_chars must be an integer >= 1")
    remaining = max_chars
    candidates: list[RetrievedCandidate] = []
    supplied: list[SuppliedEvidence] = []
    for hit in result.hits:
        chunk = hit.chunk
        fits = len(chunk.text) <= remaining
        candidates.append(
            RetrievedCandidate(
                rank=hit.rank,
                score=hit.score,
                chunk_id=chunk.chunk_id,
                doc_id=chunk.doc_id,
                doc_version=chunk.doc_version,
                heading_path=chunk.heading_path,
                content_sha256=chunk.content_sha256,
                supplied=fits,
                omitted_reason=None if fits else "exceeds_remaining_budget",
            )
        )
        if fits:
            remaining -= len(chunk.text)
            supplied.append(
                SuppliedEvidence(
                    rank=hit.rank,
                    score=hit.score,
                    chunk_id=chunk.chunk_id,
                    doc_id=chunk.doc_id,
                    doc_version=chunk.doc_version,
                    doc_title=chunk.doc_title,
                    heading_path=chunk.heading_path,
                    content_sha256=chunk.content_sha256,
                    text=chunk.text,
                )
            )
    return RetrievalRecord(
        query=result.query,
        top_k=result.top_k,
        min_score=result.min_score,
        max_chars=max_chars,
        provider=result.provider,
        model_id=result.model_id,
        dimensions=result.dimensions,
        corpus_sha256=result.corpus_sha256,
        chunks_scored=result.chunks_scored,
        candidates=tuple(candidates),
        supplied=tuple(supplied),
    )
