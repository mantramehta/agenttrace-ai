"""The generic retrieval checks, driven by hand-built evidence (no ShopDesk, no agent run).

They show the checks depend only on `RetrievalEvidence`: the citation syntax is supplied by the
caller, and nothing here imports a domain package.
"""

import re
import subprocess
import sys

import pytest

from agenttrace.evaluation import AssertionOutcome
from agenttrace.evaluation.retrieval import (
    CitationsSuppliedParams,
    ReceivedItem,
    RequiredEvidenceParams,
    RetrievalEvidence,
    RetrievalIdentityParams,
    SearchObservation,
    _NoParams,
    check_citations_supplied,
    check_required_evidence,
    check_retrieval_identity,
    check_retrieval_provenance,
    check_retrieval_succeeded,
    retrieval_assertion_kinds,
)
from agenttrace.rag import Chunk, RetrievalRecord
from agenttrace.rag.evidence import RetrievedCandidate, SuppliedEvidence

PASSED = AssertionOutcome.PASSED
FAILED = AssertionOutcome.FAILED
INSUFFICIENT = AssertionOutcome.INSUFFICIENT_EVIDENCE
NO = _NoParams()
ANGLE = re.compile(r"<<(\S+?)>>")  # a made-up syntax: the checks must not assume any


def chunk(doc: str, body: str = "body") -> Chunk:
    return Chunk(
        chunk_id=f"{doc}#intro",
        doc_id=doc,
        doc_version=1,
        doc_title=doc,
        heading_path=(),
        section_index=0,
        text=body,
    )


def record(supplied: list[Chunk], omitted: list[Chunk] = ()) -> RetrievalRecord:  # type: ignore[assignment]
    everything = [*supplied, *omitted]
    cands = tuple(
        RetrievedCandidate(
            rank=i,
            score=1.0 - i / 10,
            chunk_id=c.chunk_id,
            doc_id=c.doc_id,
            doc_version=1,
            heading_path=(),
            content_sha256=c.content_sha256,
            supplied=c in supplied,
            omitted_reason=None if c in supplied else "exceeds_remaining_budget",
        )
        for i, c in enumerate(everything, 1)
    )
    items = tuple(
        SuppliedEvidence(
            rank=cands[everything.index(c)].rank,
            score=cands[everything.index(c)].score,
            chunk_id=c.chunk_id,
            doc_id=c.doc_id,
            doc_version=1,
            doc_title=c.doc_title,
            heading_path=(),
            content_sha256=c.content_sha256,
            text=c.text,
        )
        for c in supplied
    )
    return RetrievalRecord(
        query="q",
        top_k=5,
        min_score=None,
        max_chars=1_000,
        provider="p",
        model_id="m",
        dimensions=2,
        corpus_sha256="c" * 64,
        chunks_scored=len(everything),
        candidates=cands,
        supplied=items,
    )


def search(rec: RetrievalRecord, index: int = 1) -> SearchObservation:
    received = tuple(ReceivedItem(s.chunk_id, s.doc_version, s.text) for s in rec.supplied)
    return SearchObservation(
        call_index=index, call_id=f"c{index}", state="retrieved", record=rec, received=received
    )


def evidence(*searches: SearchObservation, text: str | None = "answer", complete: bool = True):
    return RetrievalEvidence(
        complete=complete, searches=searches, final_text=text, citation_pattern=ANGLE
    )


A, B, G = chunk("a"), chunk("b"), chunk("g")


def test_citation_syntax_comes_from_the_caller() -> None:
    ev = evidence(search(record([A], [B])), text="see <<a#intro>> and [policy:b#intro]")
    check = check_citations_supplied(ev, CitationsSuppliedParams())
    assert check.outcome is PASSED  # only the caller's syntax counts; the bracket form is prose
    assert check.actual == {  # type: ignore[comparison-overlap]
        "citations": ["a#intro"],
        "supplied": ["a#intro"],
        "retrieved_but_omitted": [],
        "never_retrieved": [],
    }


def test_omitted_and_fabricated_citations_fail_separately() -> None:
    ev = evidence(search(record([A], [B])), text="<<b#intro>> <<zzz#intro>>")
    check = check_citations_supplied(ev, CitationsSuppliedParams())
    assert check.outcome is FAILED
    assert check.actual["retrieved_but_omitted"] == ["b#intro"]  # type: ignore[index]
    assert check.actual["never_retrieved"] == ["zzz#intro"]  # type: ignore[index]


def test_citations_are_never_checked_against_candidates_alone() -> None:
    """Candidate-only evidence is not supporting evidence: a citation to it fails."""
    ev = evidence(search(record([], [A])), text="<<a#intro>>")
    assert check_citations_supplied(ev, CitationsSuppliedParams()).outcome is FAILED


def required(*ids: str, level: str = "supplied") -> RequiredEvidenceParams:
    return RequiredEvidenceParams(chunk_ids=ids, level=level)  # type: ignore[arg-type]


def test_required_evidence_levels() -> None:
    ev = evidence(search(record([A], [B])))
    assert check_required_evidence(ev, required("a#intro")).outcome is PASSED
    assert check_required_evidence(ev, required("b#intro")).outcome is FAILED  # omitted
    assert check_required_evidence(ev, required("b#intro", level="candidates")).outcome is PASSED


def test_incomplete_runs_make_missing_evidence_insufficient_not_failed() -> None:
    ev = evidence(text=None, complete=False)
    assert check_required_evidence(ev, required("a#intro")).outcome is INSUFFICIENT
    assert check_citations_supplied(ev, CitationsSuppliedParams()).outcome is INSUFFICIENT


def test_an_unrecorded_search_makes_absence_unprovable() -> None:
    lost = SearchObservation(call_index=2, call_id="c2", state="unrecorded")
    ev = evidence(search(record([A])), lost, text="<<zzz#intro>>")
    assert check_citations_supplied(ev, CitationsSuppliedParams()).outcome is INSUFFICIENT
    assert (
        check_required_evidence(ev, RequiredEvidenceParams(chunk_ids=("zzz#intro",))).outcome
        is INSUFFICIENT
    )


def test_infrastructure_error_and_zero_hits_are_different_results() -> None:
    failed = SearchObservation(call_index=1, call_id="c1", state="failed", error_code="Boom")
    check = check_retrieval_succeeded(evidence(failed, complete=False, text=None), NO)
    assert check.outcome is INSUFFICIENT and "Boom" in check.explanation
    zero = check_retrieval_succeeded(evidence(search(record([]))), NO)
    assert zero.outcome is PASSED and zero.actual["zero_hits"] == 1  # type: ignore[index]


def test_provenance_and_identity_on_hand_built_records() -> None:
    ok = evidence(search(record([A], [B]), 1), search(record([A], [B]), 2))
    assert check_retrieval_provenance(ok, NO).outcome is PASSED
    assert check_retrieval_identity(ok, RetrievalIdentityParams(model_id="m")).outcome is PASSED
    assert check_retrieval_identity(ok, RetrievalIdentityParams(model_id="x")).outcome is FAILED
    other = record([A], [B]).model_copy(update={"corpus_sha256": "d" * 64})
    mixed = evidence(search(record([A], [B]), 1), search(other, 2))
    assert check_retrieval_identity(mixed, RetrievalIdentityParams()).outcome is INSUFFICIENT


def test_empty_evidence_never_passes_any_kind() -> None:
    """No retrieval and no answer: required things fail (complete run), the rest are unproven."""
    kinds = retrieval_assertion_kinds(lambda ev: ev)
    outcomes = {}
    for kind in kinds:
        params = {"required_evidence": {"chunk_ids": ["x"]}}.get(kind.name, {})
        outcomes[kind.name] = kind.check(
            evidence(text=None), kind.params_model.model_validate(params)
        )
    assert {name: c.outcome for name, c in outcomes.items()} == {
        "retrieval_performed": FAILED,
        "retrieval_succeeded": INSUFFICIENT,
        "retrieval_provenance": INSUFFICIENT,
        "retrieval_supplied_matches_result": INSUFFICIENT,
        "retrieval_identity": INSUFFICIENT,
        "retrieval_correlation": INSUFFICIENT,
        "citations_supplied": INSUFFICIENT,
        "required_evidence": FAILED,
    }


@pytest.mark.parametrize("module", ["agenttrace.evaluation.retrieval", "agenttrace.evaluation"])
def test_imports_cleanly_in_a_fresh_interpreter_without_shopdesk(module: str) -> None:
    code = f"import sys, {module}; assert not any(m.startswith('shopdesk') for m in sys.modules)"
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
