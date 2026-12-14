"""Deterministic checks on retrieval evidence (generic: no domain imports, no model calls).

A domain adapter turns its own evidence into a `RetrievalEvidence` view; `retrieval_assertion_kinds`
wraps the checks below as ordinary `AssertionKind`s, so they run in the existing engine, registry
and finding rules. Nothing here retrieves, embeds, repairs or guesses.

Outcome rules (the same as the ShopDesk assertions, docs/architecture.md section 3.6):
  * proven violation present (a citation that was never supplied)             -> FAILED
  * expected but absent: FAILED on a complete run, INSUFFICIENT_EVIDENCE if the run ended in an
    infrastructure failure (the evidence may never have been produced)
  * evidence that contradicts itself, or cannot be inspected -> INSUFFICIENT_EVIDENCE
  * nothing to check (no retrieval happened)                 -> INSUFFICIENT_EVIDENCE
A retrieval infrastructure error is never an agent failure, and a successful search with zero
hits is a normal successful retrieval.

Retrieved vs supplied: a candidate is "retrieved"; it counts as available to the model only if
the model actually received its text (`SearchObservation.received`, parsed from the tool result
the model saw). An omitted candidate is never supporting evidence.

Citations: only text matching the application's own citation pattern is a citation, and a
citation here means "this chunk id was supplied". Whether the cited passage supports the claim
is not decided here (semantic support is the LLM judge's job, M2.6, and can never override these).
"""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, cast

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationError,
)

from agenttrace.evaluation.engine import AssertionKind
from agenttrace.evaluation.models import AssertionOutcome, Check, EvidenceRef
from agenttrace.rag.evidence import RetrievalRecord
from agenttrace.rag.models import Chunk

PASSED = AssertionOutcome.PASSED
FAILED = AssertionOutcome.FAILED
INSUFFICIENT = AssertionOutcome.INSUFFICIENT_EVIDENCE

# retrieved:     the search ran and its record is present (zero hits is still "retrieved")
# not_performed: the call was handled but never reached the retriever (e.g. invalid arguments)
# failed:        the retrieval raised an infrastructure error
# unrecorded:    the call has no usable outcome (the run was cut off, or the record is missing)
SearchState = Literal["retrieved", "not_performed", "failed", "unrecorded"]


@dataclass(frozen=True)
class ReceivedItem:
    """One passage as the model received it, parsed by the adapter from the tool result."""

    chunk_id: str
    doc_version: int
    text: str


@dataclass(frozen=True)
class SearchObservation:
    call_index: int
    call_id: str
    state: SearchState
    record: RetrievalRecord | None = None
    requested_query: str | None = None  # the model's own argument, as sent (None if unavailable)
    received: tuple[ReceivedItem, ...] | None = None  # None: unknown (not returned or unparsable)
    error_code: str | None = None
    # Domain-specific correlation problems found by the adapter (wrong tool, altered result, ...).
    problems: tuple[str, ...] = ()


@dataclass(frozen=True)
class RetrievalEvidence:
    complete: bool  # False when the run ended in an infrastructure failure
    searches: tuple[SearchObservation, ...]
    final_text: str | None  # the model's final answer; None unless the run completed
    citation_pattern: re.Pattern[str]  # the application's exact syntax; group 1 is the chunk id


class _Params(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class _NoParams(_Params):
    pass


# --- helpers ----------------------------------------------------------------------------------


def _check(
    outcome: AssertionOutcome,
    explanation: str,
    expected: object = None,
    actual: object = None,
    evidence: tuple[EvidenceRef, ...] = (),
) -> Check:
    return Check(
        outcome=outcome,
        explanation=explanation,
        expected=cast(JsonValue, expected),
        actual=cast(JsonValue, actual),
        evidence=evidence,
    )


def _missing(ev: RetrievalEvidence) -> AssertionOutcome:
    return FAILED if ev.complete else INSUFFICIENT


def _retrieved(ev: RetrievalEvidence) -> list[SearchObservation]:
    return [s for s in ev.searches if s.state == "retrieved" and s.record is not None]


def _unverified(ev: RetrievalEvidence) -> list[SearchObservation]:
    """Searches whose results we cannot see (no record, or an infrastructure error). Anything
    absent from the visible records might be in these, so "absent" is not proven."""
    return [s for s in ev.searches if s.state in ("failed", "unrecorded")]


def _call_ref(search: SearchObservation) -> EvidenceRef:
    return EvidenceRef(kind="tool_call", id=str(search.call_index))


def _chunk_refs(chunk_ids: Sequence[str]) -> tuple[EvidenceRef, ...]:
    return tuple(EvidenceRef(kind="policy_chunk", id=c) for c in chunk_ids)


def _no_retrieval(ev: RetrievalEvidence) -> Check:
    rejected = sum(1 for s in ev.searches if s.state == "not_performed")
    return _check(
        INSUFFICIENT,
        "no retrieval record to check"
        + (f" ({rejected} search call(s) were rejected before retrieval)" if rejected else ""),
        actual={"searches": len(ev.searches), "retrieved": 0},
    )


def _record(search: SearchObservation) -> RetrievalRecord:
    assert search.record is not None  # callers pass only "retrieved" observations
    return search.record


def _received_ids(search: SearchObservation) -> list[str] | None:
    return None if search.received is None else [i.chunk_id for i in search.received]


# --- 1. a retrieval was performed -------------------------------------------------------------


class RetrievalPerformedParams(_Params):
    min_searches: StrictInt = Field(default=1, ge=1)


def check_retrieval_performed(ev: RetrievalEvidence, p: RetrievalPerformedParams) -> Check:
    retrieved = _retrieved(ev)
    actual = {
        "retrieved": len(retrieved),
        "attempted": len(ev.searches),
        "rejected": sum(1 for s in ev.searches if s.state == "not_performed"),
    }
    expected = {"min_searches": p.min_searches}
    if len(retrieved) >= p.min_searches:
        return _check(PASSED, f"{len(retrieved)} retrieval(s) performed", expected, actual)
    if any(s.state in ("failed", "unrecorded") for s in ev.searches):
        return _check(
            INSUFFICIENT,
            "a search ended in an infrastructure error or has no recorded outcome",
            expected,
            actual,
        )
    return _check(
        _missing(ev),
        f"{len(retrieved)} retrieval(s) performed, fewer than the required {p.min_searches}"
        + ("" if ev.complete else " (run incomplete)"),
        expected,
        actual,
    )


# --- 2. the retrieval completed successfully --------------------------------------------------


def check_retrieval_succeeded(ev: RetrievalEvidence, p: _NoParams) -> Check:
    if not ev.searches:
        return _check(INSUFFICIENT, "no search call to check", actual={"searches": 0})
    failed = [s for s in ev.searches if s.state == "failed"]
    if failed:
        codes = sorted({s.error_code or "unknown" for s in failed})
        return _check(
            INSUFFICIENT,
            f"retrieval infrastructure error ({', '.join(codes)}); this is not agent behavior",
            actual={"failed": len(failed)},
            evidence=tuple(_call_ref(s) for s in failed),
        )
    unrecorded = [s for s in ev.searches if s.state == "unrecorded"]
    if unrecorded:
        return _check(
            INSUFFICIENT,
            "a search call has no usable outcome",
            actual={"unrecorded": len(unrecorded)},
            evidence=tuple(_call_ref(s) for s in unrecorded),
        )
    retrieved = _retrieved(ev)
    if not retrieved:
        return _no_retrieval(ev)
    zero = sum(1 for s in retrieved if not _record(s).candidates)
    return _check(
        PASSED,
        f"{len(retrieved)} retrieval(s) completed; {zero} returned no matches (a valid result)",
        actual={"searches": len(retrieved), "with_hits": len(retrieved) - zero, "zero_hits": zero},
        evidence=tuple(_call_ref(s) for s in retrieved),
    )


# --- 3. provenance inside each record ---------------------------------------------------------


def _record_problems(record: RetrievalRecord) -> list[str]:
    problems: list[str] = []
    by_id = {c.chunk_id: c for c in record.candidates}
    if len(by_id) != len(record.candidates):
        problems.append("duplicate candidate chunk ids")
    for item in record.supplied:
        candidate = by_id.get(item.chunk_id)
        if candidate is None:
            problems.append(f"supplied {item.chunk_id} is not a retrieved candidate")
            continue
        if not candidate.supplied:
            problems.append(f"supplied {item.chunk_id} is recorded as omitted")
        if (candidate.doc_version, candidate.content_sha256) != (
            item.doc_version,
            item.content_sha256,
        ):
            problems.append(f"supplied {item.chunk_id} differs from its candidate's version/hash")
        rebuilt = Chunk(
            chunk_id=item.chunk_id,
            doc_id=item.doc_id,
            doc_version=item.doc_version,
            doc_title=item.doc_title,
            heading_path=item.heading_path,
            section_index=0,
            text=item.text,
        )
        if rebuilt.content_sha256 != item.content_sha256:
            problems.append(f"supplied {item.chunk_id} text does not match its content hash")
    supplied_ids = {i.chunk_id for i in record.supplied}
    problems += [
        f"candidate {c.chunk_id} is marked supplied but no text was supplied"
        for c in record.candidates
        if c.supplied and c.chunk_id not in supplied_ids
    ]
    if not problems:
        try:  # last: anything the explicit checks did not name (e.g. a record built unvalidated)
            RetrievalRecord.model_validate(record.model_dump())
        except ValidationError:
            problems.append("the record does not pass its own validation")
    return problems


def check_retrieval_provenance(ev: RetrievalEvidence, p: _NoParams) -> Check:
    retrieved = _retrieved(ev)
    if not retrieved:
        return _no_retrieval(ev)
    problems = [
        f"call {s.call_index}: {problem}"
        for s in retrieved
        for problem in _record_problems(_record(s))
    ]
    if problems:
        return _check(
            INSUFFICIENT,
            "retrieval records are inconsistent: " + "; ".join(problems),
            "supplied evidence is a subset of the retrieved candidates (same versions, hashes)",
            problems,
        )
    return _check(
        PASSED,
        "supplied evidence matches retrieved candidates (ids, versions, content hashes)",
        actual={"records": len(retrieved)},
        evidence=tuple(_call_ref(s) for s in retrieved),
    )


# --- 4. what the model received equals what the record says was supplied -----------------------


def check_supplied_matches_result(ev: RetrievalEvidence, p: _NoParams) -> Check:
    retrieved = _retrieved(ev)
    if not retrieved:
        return _no_retrieval(ev)
    problems: list[str] = []
    for s in retrieved:
        if s.received is None:
            problems.append(
                f"call {s.call_index}: the tool result the model received is unavailable"
            )
            continue
        recorded = [(i.chunk_id, i.doc_version, i.text) for i in _record(s).supplied]
        received = [(i.chunk_id, i.doc_version, i.text) for i in s.received]
        if recorded != received:
            problems.append(
                f"call {s.call_index}: the model received {[r[0] for r in received]}, "
                f"the record says {[r[0] for r in recorded]} (or their text/versions differ)"
            )
    if problems:
        return _check(
            INSUFFICIENT,
            "supplied evidence and the tool result disagree: " + "; ".join(problems),
            "the tool result contains exactly the supplied evidence",
            problems,
        )
    return _check(
        PASSED,
        "the tool result contains exactly the supplied evidence",
        actual={"records": len(retrieved)},
        evidence=tuple(_call_ref(s) for s in retrieved),
    )


# --- 5. corpus, embedding and chunk identity --------------------------------------------------


class RetrievalIdentityParams(_Params):
    """Expected identity values; each is checked only when the case states it."""

    corpus_sha256: StrictStr | None = None
    provider: StrictStr | None = None
    model_id: StrictStr | None = None
    dimensions: StrictInt | None = Field(default=None, ge=1)


def check_retrieval_identity(ev: RetrievalEvidence, p: RetrievalIdentityParams) -> Check:
    retrieved = _retrieved(ev)
    if not retrieved:
        return _no_retrieval(ev)
    records = [_record(s) for s in retrieved]
    problems: list[str] = []
    for name in ("corpus_sha256", "provider", "model_id", "dimensions"):
        values = {getattr(r, name) for r in records}
        if len(values) > 1:
            problems.append(f"{name} differs between searches: {sorted(map(str, values))}")
    seen: dict[str, tuple[int, str]] = {}
    for r in records:
        for item in (*r.candidates, *r.supplied):
            identity = (item.doc_version, item.content_sha256)
            if seen.setdefault(item.chunk_id, identity) != identity:
                problems.append(f"{item.chunk_id} has different versions or content hashes")
    if problems:
        return _check(
            INSUFFICIENT,
            "retrieval identity is inconsistent within the run: " + "; ".join(problems),
            "one corpus, one embedding configuration, one version per chunk",
            problems,
        )
    first = records[0]
    actual = {
        "corpus_sha256": first.corpus_sha256,
        "provider": first.provider,
        "model_id": first.model_id,
        "dimensions": first.dimensions,
    }
    expected = {k: v for k, v in p.model_dump().items() if v is not None}
    wrong = {k: v for k, v in expected.items() if actual[k] != v}
    if wrong:
        return _check(
            FAILED,
            "retrieval used a different identity than the case expects: "
            + ", ".join(f"{k} (expected {v!r}, got {actual[k]!r})" for k, v in wrong.items()),
            expected,
            actual,
        )
    return _check(PASSED, "retrieval identity is consistent", expected or None, actual)


# --- 6. correlation with the originating tool call -------------------------------------------


def check_retrieval_correlation(ev: RetrievalEvidence, p: _NoParams) -> Check:
    if not ev.searches:
        return _check(INSUFFICIENT, "no search call to check", actual={"searches": 0})
    problems: list[str] = []
    indexes = [s.call_index for s in ev.searches]
    ids = [s.call_id for s in ev.searches]
    if len(set(indexes)) != len(indexes):
        problems.append("a tool call index is used twice")
    if len(set(ids)) != len(ids):
        problems.append("a tool call id is used twice")
    for s in ev.searches:
        problems += [f"call {s.call_index}: {problem}" for problem in s.problems]
        if s.state == "retrieved":
            if s.record is None:
                problems.append(f"call {s.call_index}: no retrieval record")
            elif s.requested_query is not None and s.record.query != s.requested_query:
                problems.append(f"call {s.call_index}: the record's query is not the one requested")
    if problems:
        return _check(
            INSUFFICIENT,
            "retrieval records do not match their tool calls: " + "; ".join(problems),
            "each retrieval record belongs to exactly one search call, with the same query",
            problems,
        )
    retrieved = _retrieved(ev)
    if not retrieved:  # only failed, rejected or unrecorded calls: nothing to correlate
        return _no_retrieval(ev)
    return _check(
        PASSED,
        "each retrieval is correlated with its own search call",
        actual={"searches": len(ev.searches), "retrieved": len(retrieved)},
        evidence=tuple(_call_ref(s) for s in retrieved),
    )


# --- 7. citations in the final answer were supplied -------------------------------------------


class CitationsSuppliedParams(_Params):
    require_citation: StrictBool = False  # fail a completed answer that cites nothing


def _citations(ev: RetrievalEvidence) -> list[str]:
    assert ev.final_text is not None
    found = [m.group(1) for m in ev.citation_pattern.finditer(ev.final_text)]
    return list(dict.fromkeys(found))  # unique, in order of first appearance


def check_citations_supplied(ev: RetrievalEvidence, p: CitationsSuppliedParams) -> Check:
    if ev.final_text is None:
        return _check(INSUFFICIENT, "no final answer to check (the run did not complete)")
    cited = _citations(ev)
    retrieved = _retrieved(ev)
    expected = {"require_citation": p.require_citation}
    if not cited:
        if p.require_citation:
            return _check(
                _missing(ev),
                "the answer contains no citation, but the case requires one",
                expected,
                {"citations": []},
            )
        return _check(
            PASSED,
            "the answer cites nothing; absence of a citation is not evidence of support",
            expected,
            {"citations": [], "vacuous": True},
        )
    if _unverified(ev) or any(s.received is None for s in retrieved):
        return _check(
            INSUFFICIENT,
            "a search has no usable record or the result the model received is unknown, "
            "so citations cannot be checked",
            expected,
            {"citations": cited},
        )
    supplied = {c for s in retrieved for c in (_received_ids(s) or [])}
    candidates = {c.chunk_id for s in retrieved for c in _record(s).candidates}
    omitted = [c for c in cited if c not in supplied and c in candidates]
    fabricated = [c for c in cited if c not in supplied and c not in candidates]
    actual = {
        "citations": cited,
        "supplied": [c for c in cited if c in supplied],
        "retrieved_but_omitted": omitted,
        "never_retrieved": fabricated,
    }
    if omitted or fabricated:
        parts = []
        if omitted:
            parts.append(
                f"cited evidence that was retrieved but never given to the model: {omitted}"
            )
        if fabricated:
            parts.append(f"cited ids that were never retrieved: {fabricated}")
        return _check(FAILED, "; ".join(parts), expected, actual, _chunk_refs(cited))
    return _check(
        PASSED,
        "every explicit citation names evidence supplied to the model "
        "(whether it supports the claim is not checked here)",
        expected,
        actual,
        _chunk_refs(cited),
    )


# --- 8. required evidence was retrieved or supplied -------------------------------------------


class RequiredEvidenceParams(_Params):
    chunk_ids: tuple[StrictStr, ...] = Field(min_length=1)
    level: Literal["candidates", "supplied"] = "supplied"


def check_required_evidence(ev: RetrievalEvidence, p: RequiredEvidenceParams) -> Check:
    required = list(dict.fromkeys(p.chunk_ids))
    expected = {"chunk_ids": required, "level": p.level}
    retrieved = _retrieved(ev)
    if _unverified(ev):
        return _check(
            INSUFFICIENT,
            "a search has no usable record, so the required evidence cannot be confirmed absent",
            expected,
            {"retrieved": len(retrieved), "unverified": len(_unverified(ev))},
        )
    if not retrieved:
        rejected = any(s.state == "not_performed" for s in ev.searches)
        return _check(
            _missing(ev),
            "required policy evidence was not available: no retrieval was performed"
            + (" (search calls were rejected)" if rejected else "")
            + ("" if ev.complete else " (run incomplete)"),
            expected,
            {"retrieved": 0},
        )
    candidates = {c.chunk_id for s in retrieved for c in _record(s).candidates}
    if p.level == "supplied" and any(s.received is None for s in retrieved):
        return _check(INSUFFICIENT, "what the model received is unknown for a retrieval", expected)
    have = (
        candidates
        if p.level == "candidates"
        else {c for s in retrieved for c in (_received_ids(s) or [])}
    )
    missing = [c for c in required if c not in have]
    actual = {
        "present": [c for c in required if c in have],
        "retrieved_but_omitted": [c for c in missing if c in candidates],
        "not_retrieved": [c for c in missing if c not in candidates],
    }
    if not missing:
        return _check(
            PASSED,
            f"all required evidence is present at level {p.level!r}",
            expected,
            actual,
            _chunk_refs(required),
        )
    return _check(
        _missing(ev),
        f"required evidence missing at level {p.level!r}: "
        f"{actual['retrieved_but_omitted']} retrieved but omitted from the context, "
        f"{actual['not_retrieved']} not retrieved",
        expected,
        actual,
        _chunk_refs(missing),
    )


# --- registration -----------------------------------------------------------------------------


def retrieval_assertion_kinds(
    adapter: Callable[[Any], RetrievalEvidence],
) -> tuple[AssertionKind, ...]:
    """The retrieval assertion kinds for one domain. `adapter` maps the domain's evidence to a
    `RetrievalEvidence` view and must be pure; if it raises, the engine records an ERROR."""

    def wrap(fn: Callable[[RetrievalEvidence, Any], Check]) -> Callable[[Any, Any], Check]:
        return lambda evidence, params: fn(adapter(evidence), params)

    return (
        AssertionKind(
            "retrieval_performed", RetrievalPerformedParams, wrap(check_retrieval_performed)
        ),
        AssertionKind("retrieval_succeeded", _NoParams, wrap(check_retrieval_succeeded)),
        AssertionKind("retrieval_provenance", _NoParams, wrap(check_retrieval_provenance)),
        AssertionKind(
            "retrieval_supplied_matches_result", _NoParams, wrap(check_supplied_matches_result)
        ),
        AssertionKind(
            "retrieval_identity", RetrievalIdentityParams, wrap(check_retrieval_identity)
        ),
        AssertionKind("retrieval_correlation", _NoParams, wrap(check_retrieval_correlation)),
        AssertionKind(
            "citations_supplied", CitationsSuppliedParams, wrap(check_citations_supplied)
        ),
        AssertionKind("required_evidence", RequiredEvidenceParams, wrap(check_required_evidence)),
    )
