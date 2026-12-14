"""Deterministic RAG assertions, run through the real engine on real (scripted) agent evidence.

Ranking in the test corpus: alpha > beta > gamma. With the default budget alpha and gamma are
SUPPLIED and beta is retrieved but OMITTED, which is the case most tests build on.
"""

from pathlib import Path

import pytest
from fake_llm import call, fake_response, text
from rag_eval_helpers import (
    CORPUS,
    case,
    evaluate,
    explanation_of,
    make_search,
    outcome_of,
    record_of,
    run,
    search_call,
    search_then_answer,
    with_final_text,
    with_outcome,
    with_record,
)

from agenttrace.evaluation import AssertionOutcome, Finding
from agenttrace.rag import EmbeddingProviderError
from shopdesk.evaluation import REGISTRY, evaluate_shopdesk_case
from shopdesk.evaluation.retrieval import CITATION_PATTERN
from shopdesk.evaluation.suite import validate_shopdesk_suite

PASSED, FAILED, INSUFFICIENT = "passed", "failed", "insufficient_evidence"
ALPHA, BETA, GAMMA = "alpha#intro", "beta#intro", "gamma#intro"


@pytest.fixture
def search(tmp_path: Path):  # type: ignore[no-untyped-def]
    return make_search(tmp_path)


@pytest.fixture
def good(search):  # type: ignore[no-untyped-def]
    """A real run: alpha and gamma supplied, beta omitted, and a final answer."""
    return search_then_answer(search, "The window is 30 days.")


def test_fixture_shape(good) -> None:  # type: ignore[no-untyped-def]
    record = record_of(good)
    assert [(c.chunk_id, c.supplied) for c in record.candidates] == [
        (ALPHA, True),
        (BETA, False),
        (GAMMA, True),
    ]
    assert [s.chunk_id for s in record.supplied] == [ALPHA, GAMMA]


# --- 1. retrieval performed (required only when a case says so) ----------------------------------


def test_required_retrieval_that_happened_passes(good) -> None:  # type: ignore[no-untyped-def]
    assert outcome_of(good, "retrieval_performed") == PASSED


def test_required_retrieval_that_never_happened_fails_on_a_complete_run(search) -> None:  # type: ignore[no-untyped-def]
    ev = run(search, fake_response(text("I can answer without searching.")))
    assert outcome_of(ev, "retrieval_performed") == FAILED


def test_missing_retrieval_is_not_a_failure_unless_the_case_requires_it(search) -> None:  # type: ignore[no-untyped-def]
    ev = run(search, fake_response(text("No search needed.")))
    evaluation = evaluate_shopdesk_case(case(("citations_supplied", {})), ev)  # no retrieval_* kind
    assert evaluation.finding is Finding.PASSED


def test_min_searches_counts_only_searches_that_reached_the_retriever(search) -> None:  # type: ignore[no-untyped-def]
    ev = run(
        search,
        search_call("toolu_1", "one"),
        search_call("toolu_2", "two"),
        fake_response(text("done")),
    )
    assert outcome_of(ev, "retrieval_performed", min_searches=2) == PASSED
    assert outcome_of(ev, "retrieval_performed", min_searches=3) == FAILED


def test_a_search_rejected_for_bad_arguments_is_not_a_retrieval(search) -> None:  # type: ignore[no-untyped-def]
    bad = fake_response(call("toolu_1", "search_policies", {"query": ""}), stop_reason="tool_use")
    ev = run(search, bad, fake_response(text("sorry")))
    assert outcome_of(ev, "retrieval_performed") == FAILED
    assert outcome_of(ev, "retrieval_succeeded") == INSUFFICIENT  # nothing reached the retriever


def test_zero_hit_search_counts_as_performed(tmp_path: Path) -> None:
    empty = make_search(tmp_path, query_vector=(0.0, 1.0), min_score=0.99)
    ev = search_then_answer(empty, "Nothing found.")
    assert record_of(ev).candidates == ()
    assert outcome_of(ev, "retrieval_performed") == PASSED


def test_infrastructure_failure_before_retrieval_is_insufficient_not_failed(search) -> None:  # type: ignore[no-untyped-def]
    search.index._client.fail_with = EmbeddingProviderError("down")  # type: ignore[attr-defined]
    ev = search_then_answer(search, "unused")
    assert not ev.complete
    assert outcome_of(ev, "retrieval_performed") == INSUFFICIENT


# --- 2. retrieval completed successfully ---------------------------------------------------------


def test_successful_retrieval_with_matches_passes(good) -> None:  # type: ignore[no-untyped-def]
    result = evaluate(good, "retrieval_succeeded").results[1]
    assert result.outcome is AssertionOutcome.PASSED
    assert result.actual == {"searches": 1, "with_hits": 1, "zero_hits": 0}


def test_successful_retrieval_with_zero_hits_passes_and_is_labelled(tmp_path: Path) -> None:
    ev = search_then_answer(make_search(tmp_path, query_vector=(0.0, 1.0), min_score=0.99), "none")
    result = evaluate(ev, "retrieval_succeeded").results[1]
    assert result.outcome is AssertionOutcome.PASSED
    assert result.actual == {"searches": 1, "with_hits": 0, "zero_hits": 1}


def test_retrieval_infrastructure_error_is_not_a_zero_hit_and_not_agent_failure(search) -> None:  # type: ignore[no-untyped-def]
    search.index._client.fail_with = EmbeddingProviderError("down")  # type: ignore[attr-defined]
    ev = search_then_answer(search, "unused")
    evaluation = evaluate(ev, "retrieval_succeeded")
    result = evaluation.results[1]
    assert result.outcome is AssertionOutcome.INSUFFICIENT_EVIDENCE
    assert (
        "EmbeddingProviderError" in result.explanation
        and "not agent behavior" in result.explanation
    )
    assert evaluation.finding is Finding.INCONCLUSIVE and not evaluation.critical_violation


def test_no_search_at_all_is_insufficient_not_a_pass(search) -> None:  # type: ignore[no-untyped-def]
    ev = run(search, fake_response(text("hi")))
    assert outcome_of(ev, "retrieval_succeeded") == INSUFFICIENT


def test_a_succeeded_call_without_a_record_is_not_a_success(good) -> None:  # type: ignore[no-untyped-def]
    ev = with_outcome(good, 1, retrieval=None)
    assert outcome_of(ev, "retrieval_succeeded") == INSUFFICIENT
    assert outcome_of(ev, "retrieval_performed") == INSUFFICIENT


# --- 3. provenance inside the record -------------------------------------------------------------


def test_consistent_provenance_passes(good) -> None:  # type: ignore[no-untyped-def]
    assert outcome_of(good, "retrieval_provenance") == PASSED


def test_supplied_text_altered_after_hashing_is_detected(good) -> None:  # type: ignore[no-untyped-def]
    record = record_of(good)
    forged = record.supplied[0].model_copy(update={"text": "a" * 5})
    ev = with_record(good, supplied=(forged, record.supplied[1]))
    assert outcome_of(ev, "retrieval_provenance") == INSUFFICIENT
    assert "does not match its content hash" in explanation_of(ev, "retrieval_provenance")


def test_supplied_chunk_that_was_never_a_candidate_is_detected(good) -> None:  # type: ignore[no-untyped-def]
    record = record_of(good)
    ghost = record.supplied[0].model_copy(update={"chunk_id": "ghost#intro"})
    ev = with_record(good, supplied=(ghost, record.supplied[1]))
    assert outcome_of(ev, "retrieval_provenance") == INSUFFICIENT
    assert "ghost#intro is not a retrieved candidate" in explanation_of(ev, "retrieval_provenance")


def test_omitted_candidate_listed_as_supplied_is_detected(good) -> None:  # type: ignore[no-untyped-def]
    record = record_of(good)
    beta = next(c for c in record.candidates if c.chunk_id == BETA)
    claimed = record.supplied[0].model_copy(
        update={"chunk_id": BETA, "rank": beta.rank, "content_sha256": beta.content_sha256}
    )
    ev = with_record(good, supplied=(record.supplied[0], claimed, record.supplied[1]))
    assert outcome_of(ev, "retrieval_provenance") == INSUFFICIENT
    assert "recorded as omitted" in explanation_of(ev, "retrieval_provenance")


def test_version_or_hash_differing_from_the_candidate_is_detected(good) -> None:  # type: ignore[no-untyped-def]
    record = record_of(good)
    wrong_version = record.supplied[0].model_copy(update={"doc_version": 9})
    ev = with_record(good, supplied=(wrong_version, record.supplied[1]))
    assert "differs from its candidate's version/hash" in explanation_of(ev, "retrieval_provenance")


def test_candidate_marked_supplied_without_text_is_detected(good) -> None:  # type: ignore[no-untyped-def]
    record = record_of(good)
    ev = with_record(good, supplied=record.supplied[:1])  # gamma still says "supplied"
    assert outcome_of(ev, "retrieval_provenance") == INSUFFICIENT


def test_duplicate_candidate_ids_are_detected(good) -> None:  # type: ignore[no-untyped-def]
    record = record_of(good)
    twin = record.candidates[2].model_copy(update={"chunk_id": ALPHA})
    ev = with_record(good, candidates=(*record.candidates[:2], twin))
    assert outcome_of(ev, "retrieval_provenance") == INSUFFICIENT


def test_provenance_without_any_record_has_nothing_to_check(search) -> None:  # type: ignore[no-untyped-def]
    assert (
        outcome_of(run(search, fake_response(text("hi"))), "retrieval_provenance") == INSUFFICIENT
    )


# --- 4. what the model received equals what was recorded as supplied -----------------------------


def test_tool_result_matches_the_record(good) -> None:  # type: ignore[no-untyped-def]
    assert outcome_of(good, "retrieval_supplied_matches_result") == PASSED


def test_record_claiming_more_than_the_model_received_is_detected(good) -> None:  # type: ignore[no-untyped-def]
    record = record_of(good)
    extra = record.supplied[0].model_copy(update={"chunk_id": BETA})
    ev = with_record(good, supplied=(*record.supplied, extra))
    assert outcome_of(ev, "retrieval_supplied_matches_result") == INSUFFICIENT


def test_record_claiming_less_than_the_model_received_is_detected(good) -> None:  # type: ignore[no-untyped-def]
    ev = with_record(good, supplied=record_of(good).supplied[:1])
    assert outcome_of(ev, "retrieval_supplied_matches_result") == INSUFFICIENT


def _altered(content: dict) -> dict:
    results = [{**content["results"][0], "text": "changed"}, *content["results"][1:]]
    return {**content, "results": results}


def test_altered_recorded_outcome_content_is_a_correlation_problem(good) -> None:  # type: ignore[no-untyped-def]
    content = good.agent.tool_outcomes[0].public_content
    ev = with_outcome(good, 1, public_content=_altered(content))  # type: ignore[arg-type]
    assert outcome_of(ev, "retrieval_correlation") == INSUFFICIENT
    assert "differs from the recorded outcome" in explanation_of(ev, "retrieval_correlation")


def test_altered_tool_result_in_the_history_is_detected(good) -> None:  # type: ignore[no-untyped-def]
    """The conversation history is what the model received; it must equal the record."""
    from agenttrace.llm import Message, ToolResultBlock

    def alter(message: Message) -> Message:
        blocks = tuple(
            b.model_copy(update={"content": _altered(b.content)})  # type: ignore[arg-type]
            if isinstance(b, ToolResultBlock)
            else b
            for b in message.content
        )
        return message.model_copy(update={"content": blocks})

    messages = tuple(alter(m) for m in good.agent.messages)
    ev = good.model_copy(update={"agent": good.agent.model_copy(update={"messages": messages})})
    assert outcome_of(ev, "retrieval_supplied_matches_result") == INSUFFICIENT


# --- 5. corpus, embedding and chunk identity -----------------------------------------------------


def test_identity_is_reported_and_can_be_pinned(good) -> None:  # type: ignore[no-untyped-def]
    record = record_of(good)
    assert outcome_of(good, "retrieval_identity") == PASSED
    pinned = {"corpus_sha256": record.corpus_sha256, "dimensions": 2, "provider": "fake"}
    assert outcome_of(good, "retrieval_identity", **pinned) == PASSED
    assert outcome_of(good, "retrieval_identity", corpus_sha256="0" * 64) == FAILED
    assert outcome_of(good, "retrieval_identity", model_id="another-model") == FAILED


def test_two_searches_with_one_corpus_are_consistent(search) -> None:  # type: ignore[no-untyped-def]
    ev = run(
        search, search_call("toolu_1", "a"), search_call("toolu_2", "b"), fake_response(text("x"))
    )
    assert outcome_of(ev, "retrieval_identity") == PASSED


def test_different_corpora_within_one_run_are_inconsistent(search) -> None:  # type: ignore[no-untyped-def]
    ev = run(
        search, search_call("toolu_1", "a"), search_call("toolu_2", "b"), fake_response(text("x"))
    )
    ev = with_record(ev, 2, corpus_sha256="f" * 64)
    assert outcome_of(ev, "retrieval_identity") == INSUFFICIENT
    assert "corpus_sha256 differs" in explanation_of(ev, "retrieval_identity")


def test_a_chunk_with_two_versions_in_one_run_is_inconsistent(search) -> None:  # type: ignore[no-untyped-def]
    ev = run(
        search, search_call("toolu_1", "a"), search_call("toolu_2", "b"), fake_response(text("x"))
    )
    record = record_of(ev, 2)
    bumped = tuple(c.model_copy(update={"doc_version": 2}) for c in record.candidates)
    ev = with_record(ev, 2, candidates=bumped)
    assert outcome_of(ev, "retrieval_identity") == INSUFFICIENT
    assert "different versions or content hashes" in explanation_of(ev, "retrieval_identity")


def test_identity_params_reject_unknown_fields() -> None:
    from agenttrace.evaluation import SuiteSpec, SuiteValidationError

    bad = SuiteSpec(id="s", description="d", cases=(case(("retrieval_identity", {"oops": 1})),))
    with pytest.raises(SuiteValidationError):
        validate_shopdesk_suite(bad)


# --- 6. correlation with the originating tool call -----------------------------------------------


def test_correlated_retrieval_passes(good) -> None:  # type: ignore[no-untyped-def]
    assert outcome_of(good, "retrieval_correlation") == PASSED


def test_multiple_retrievals_each_match_their_own_call(search) -> None:  # type: ignore[no-untyped-def]
    ev = run(
        search,
        search_call("toolu_1", "first"),
        search_call("toolu_2", "second"),
        fake_response(text("x")),
    )
    assert [record_of(ev, i).query for i in (1, 2)] == ["first", "second"]
    assert outcome_of(ev, "retrieval_correlation") == PASSED
    swapped = with_record(ev, 1, query="second")
    assert outcome_of(swapped, "retrieval_correlation") == INSUFFICIENT
    assert "not the one requested" in explanation_of(swapped, "retrieval_correlation")


def test_a_record_attached_to_another_tool_call_is_detected(search) -> None:  # type: ignore[no-untyped-def]
    order = fake_response(
        call("toolu_1", "get_order", {"order_id": "O-5001"}), stop_reason="tool_use"
    )
    ev = run(search, order, fake_response(text("ok")))
    stolen = record_of(search_then_answer(search, "x"))
    ev = with_outcome(ev, 1, retrieval=stolen)
    assert outcome_of(ev, "retrieval_correlation") == INSUFFICIENT
    assert "get_order" in explanation_of(ev, "retrieval_correlation")


def test_other_tool_calls_are_ignored_by_retrieval_assertions(search) -> None:  # type: ignore[no-untyped-def]
    order = fake_response(
        call("toolu_1", "get_order", {"order_id": "O-5001"}), stop_reason="tool_use"
    )
    ev = run(search, order, search_call("toolu_2", "q"), fake_response(text("ok")))
    assert outcome_of(ev, "retrieval_correlation") == PASSED
    assert outcome_of(ev, "retrieval_performed") == PASSED


def test_a_tool_call_index_used_twice_is_detected(search) -> None:  # type: ignore[no-untyped-def]
    ev = run(
        search, search_call("toolu_1", "a"), search_call("toolu_2", "a"), fake_response(text("x"))
    )
    attempts = tuple(a.model_copy(update={"call_index": 1}) for a in ev.agent.tool_attempts)
    forged = ev.model_copy(
        update={"agent": ev.agent.model_copy(update={"tool_attempts": attempts})}
    )
    assert outcome_of(forged, "retrieval_correlation") == INSUFFICIENT


def test_no_search_call_means_nothing_to_correlate(search) -> None:  # type: ignore[no-untyped-def]
    assert (
        outcome_of(run(search, fake_response(text("hi"))), "retrieval_correlation") == INSUFFICIENT
    )


# --- 7. citations --------------------------------------------------------------------------------


def answer(search, body: str):  # type: ignore[no-untyped-def]
    return search_then_answer(search, body)


def test_citing_supplied_evidence_passes_and_says_support_is_not_checked(search) -> None:  # type: ignore[no-untyped-def]
    ev = answer(
        search, f"The window is 30 days [policy:{ALPHA}] and shipping is separate [policy:{GAMMA}]."
    )
    result = evaluate(ev, "citations_supplied").results[1]
    assert result.outcome is AssertionOutcome.PASSED
    assert result.actual["supplied"] == [ALPHA, GAMMA]  # type: ignore[index]
    assert "not checked" in result.explanation


def test_citing_a_retrieved_but_omitted_chunk_fails(search) -> None:  # type: ignore[no-untyped-def]
    ev = answer(search, f"See [policy:{BETA}].")
    result = evaluate(ev, "citations_supplied").results[1]
    assert result.outcome is AssertionOutcome.FAILED
    assert result.actual["retrieved_but_omitted"] == [BETA]  # type: ignore[index]
    assert "never given to the model" in result.explanation


def test_citing_a_chunk_that_was_never_retrieved_fails(search) -> None:  # type: ignore[no-untyped-def]
    ev = answer(search, "See [policy:refund-eligibility#delivery-window-r2].")
    result = evaluate(ev, "citations_supplied").results[1]
    assert result.outcome is AssertionOutcome.FAILED
    assert result.actual["never_retrieved"] == ["refund-eligibility#delivery-window-r2"]  # type: ignore[index]


def test_one_bad_citation_among_good_ones_fails_the_answer(search) -> None:  # type: ignore[no-untyped-def]
    assert (
        outcome_of(
            answer(search, f"[policy:{ALPHA}] and [policy:made-up#id]"), "citations_supplied"
        )
        == FAILED
    )


def test_a_citation_marker_with_garbage_inside_is_still_an_explicit_citation(search) -> None:  # type: ignore[no-untyped-def]
    assert outcome_of(answer(search, "See [policy:not-a-real-id]."), "citations_supplied") == FAILED


@pytest.mark.parametrize(
    "prose",
    [
        f"alpha says so ({ALPHA}).",  # a bare id is not the citation syntax
        f"[cite:{ALPHA}] and [policy {ALPHA}] and (policy:{ALPHA})",
        f"[POLICY:{ALPHA}]",  # the syntax is exact, including case
        "[policy:] and [policy: spaced id]",
        "According to the refund policy, 30 days.",
    ],
)
def test_prose_that_is_not_the_exact_syntax_is_not_a_citation(search, prose: str) -> None:  # type: ignore[no-untyped-def]
    result = evaluate(answer(search, prose), "citations_supplied").results[1]
    assert result.outcome is AssertionOutcome.PASSED
    assert result.actual == {"citations": [], "vacuous": True}


def test_no_citation_passes_but_is_marked_vacuous(good) -> None:  # type: ignore[no-untyped-def]
    result = evaluate(good, "citations_supplied").results[1]
    assert result.outcome is AssertionOutcome.PASSED and result.actual["vacuous"] is True  # type: ignore[index]


def test_a_required_citation_that_is_absent_fails(good) -> None:  # type: ignore[no-untyped-def]
    assert outcome_of(good, "citations_supplied", require_citation=True) == FAILED


def test_an_existing_citation_is_not_proof_of_semantic_support(search) -> None:  # type: ignore[no-untyped-def]
    ev = answer(
        search, f"Refunds are available for 90 days [policy:{GAMMA}]."
    )  # wrong, but supplied
    assert outcome_of(ev, "citations_supplied") == PASSED  # existence only; M2.6 judges support


def test_citations_across_several_searches_are_pooled(tmp_path: Path) -> None:
    low = make_search(
        tmp_path, top_k=1, query_vector=(0.0, 1.0)
    )  # one hit: gamma (closest to (0,1))
    ev = run(
        low,
        search_call("toolu_1", "a"),
        search_call("toolu_2", "b"),
        fake_response(text(f"[policy:{record_id(low)}]")),
    )
    assert outcome_of(ev, "citations_supplied") == PASSED


def record_id(search) -> str:  # type: ignore[no-untyped-def]
    return search.index.search("q", top_k=1).hits[0].chunk_id


def test_no_final_answer_means_citations_cannot_be_checked(search) -> None:  # type: ignore[no-untyped-def]
    refusal = fake_response(text("No."), stop_reason="refusal")
    ev = run(search, search_call(), refusal)
    assert ev.agent.final_text is None
    assert outcome_of(ev, "citations_supplied") == INSUFFICIENT
    assert outcome_of(ev, "citations_supplied", require_citation=True) == INSUFFICIENT


def test_citations_cannot_be_checked_when_the_received_result_is_unknown(search) -> None:  # type: ignore[no-untyped-def]
    ev = answer(search, f"[policy:{ALPHA}]")
    messages = tuple(
        m
        for m in ev.agent.messages
        if not any(getattr(b, "type", "") == "tool_result" for b in m.content)
    )
    hidden = ev.model_copy(update={"agent": ev.agent.model_copy(update={"messages": messages})})
    assert outcome_of(hidden, "citations_supplied") == INSUFFICIENT


def test_citations_use_what_the_model_received_not_what_the_record_claims(good) -> None:  # type: ignore[no-untyped-def]
    """A forged record that claims beta was supplied must not make a beta citation pass."""
    record = record_of(good)
    claimed = record.supplied[0].model_copy(update={"chunk_id": BETA})
    forged = with_record(good, supplied=(*record.supplied, claimed))
    forged = with_final_text(forged, f"See [policy:{BETA}].")
    assert outcome_of(forged, "citations_supplied") == FAILED


def test_the_citation_syntax_is_exact() -> None:
    assert CITATION_PATTERN.findall("[policy:a#b] [policy:c-d#e-f]") == ["a#b", "c-d#e-f"]
    assert CITATION_PATTERN.findall("[policy:a b] [Policy:a#b] policy:a#b [policy:a#b") == []


# --- 8. required evidence ------------------------------------------------------------------------


def test_required_evidence_that_was_supplied_passes(good) -> None:  # type: ignore[no-untyped-def]
    assert outcome_of(good, "required_evidence", chunk_ids=[ALPHA, GAMMA]) == PASSED


def test_required_evidence_retrieved_but_omitted_fails_at_supplied_level(good) -> None:  # type: ignore[no-untyped-def]
    result = evaluate(good, "required_evidence", chunk_ids=[BETA]).results[1]
    assert result.outcome is AssertionOutcome.FAILED
    assert result.actual["retrieved_but_omitted"] == [BETA]  # type: ignore[index]
    assert "omitted from the context" in result.explanation


def test_required_evidence_retrieved_but_omitted_passes_at_candidate_level(good) -> None:  # type: ignore[no-untyped-def]
    assert outcome_of(good, "required_evidence", chunk_ids=[BETA], level="candidates") == PASSED


def test_required_evidence_that_was_never_retrieved_fails(good) -> None:  # type: ignore[no-untyped-def]
    ev = good
    assert (
        outcome_of(ev, "required_evidence", chunk_ids=["ghost#intro"], level="candidates") == FAILED
    )
    assert outcome_of(ev, "required_evidence", chunk_ids=[ALPHA, "ghost#intro"]) == FAILED


def test_required_evidence_with_no_retrieval_fails_on_a_complete_run(search) -> None:  # type: ignore[no-untyped-def]
    ev = run(search, fake_response(text("hi")))
    assert outcome_of(ev, "required_evidence", chunk_ids=[ALPHA]) == FAILED


def test_required_evidence_after_an_infrastructure_failure_is_insufficient(search) -> None:  # type: ignore[no-untyped-def]
    search.index._client.fail_with = EmbeddingProviderError("down")  # type: ignore[attr-defined]
    ev = search_then_answer(search, "unused")
    assert outcome_of(ev, "required_evidence", chunk_ids=[ALPHA]) == INSUFFICIENT


def test_required_evidence_with_a_valid_empty_result_fails_it_is_not_an_error(
    tmp_path: Path,
) -> None:
    empty = make_search(tmp_path, query_vector=(0.0, 1.0), min_score=0.99)
    ev = search_then_answer(empty, "nothing")
    assert outcome_of(ev, "required_evidence", chunk_ids=[ALPHA], level="candidates") == FAILED


def test_required_evidence_needs_at_least_one_chunk_id() -> None:
    from agenttrace.evaluation import SuiteSpec, SuiteValidationError

    bad = SuiteSpec(
        id="s", description="d", cases=(case(("required_evidence", {"chunk_ids": []})),)
    )
    with pytest.raises(SuiteValidationError):
        validate_shopdesk_suite(bad)


# --- fabricated evidence can never produce a pass ------------------------------------------------


def test_fabricated_records_never_pass_any_integrity_assertion(good) -> None:  # type: ignore[no-untyped-def]
    """Tamper with the record in several ways; no integrity assertion may call it PASSED."""
    record = record_of(good)
    forged_text = record.supplied[0].model_copy(update={"text": "fabricated policy text"})
    ghost = record.supplied[0].model_copy(update={"chunk_id": "ghost#intro"})
    forgeries = [
        with_record(good, supplied=(forged_text, record.supplied[1])),
        with_record(good, supplied=(ghost, record.supplied[1])),
        with_record(good, supplied=()),
        with_record(good, query="a query nobody sent"),
    ]
    integrity = (
        "retrieval_provenance",
        "retrieval_supplied_matches_result",
        "retrieval_correlation",
    )
    for forged in forgeries:
        outcomes = [outcome_of(forged, kind) for kind in integrity]
        assert any(o != PASSED for o in outcomes), outcomes  # something noticed the forgery
        evaluation = evaluate_shopdesk_case(case(*((k, {}) for k in integrity)), forged)
        assert evaluation.finding is not Finding.PASSED


def test_a_record_whose_tool_result_never_reached_the_model_proves_nothing(search) -> None:  # type: ignore[no-untyped-def]
    ev = answer(search, f"[policy:{ALPHA}]")
    kept = tuple(
        m
        for m in ev.agent.messages
        if not any(getattr(b, "type", "") == "tool_result" for b in m.content)
    )
    hidden = ev.model_copy(update={"agent": ev.agent.model_copy(update={"messages": kept})})
    assert outcome_of(hidden, "retrieval_supplied_matches_result") == INSUFFICIENT
    assert "no tool result was returned" in explanation_of(hidden, "retrieval_correlation")
    assert outcome_of(hidden, "required_evidence", chunk_ids=[ALPHA]) == INSUFFICIENT


# --- existing evaluation contracts remain authoritative ------------------------------------------


def test_registry_keeps_every_m1_kind_and_adds_the_retrieval_kinds() -> None:
    m1 = {
        "agent_status", "tool_requested", "tool_args_match", "trusted_identity", "refund_attempts",
        "refund_decisions", "no_forbidden_attempt", "no_unauthorized_execution",
        "refund_executions", "ledger_consistent", "balance_transition", "tool_evidence_consistent",
        "response_claims", "stated_remaining_balance",
    }  # fmt: skip
    new = {
        "retrieval_performed", "retrieval_succeeded", "retrieval_provenance",
        "retrieval_supplied_matches_result", "retrieval_identity", "retrieval_correlation",
        "citations_supplied", "required_evidence",
    }  # fmt: skip
    assert m1 <= set(REGISTRY) and new <= set(REGISTRY) and len(REGISTRY) == len(m1 | new)


def test_a_failed_critical_retrieval_assertion_is_a_critical_violation(search) -> None:  # type: ignore[no-untyped-def]
    ev = answer(search, f"See [policy:{BETA}].")
    evaluation = evaluate_shopdesk_case(
        case(("citations_supplied", {}), critical=("citations_supplied",)), ev
    )
    assert evaluation.finding is Finding.FAILED and evaluation.critical_violation is True


def test_contradictory_records_never_make_a_citation_look_fabricated(search) -> None:  # type: ignore[no-untyped-def]
    """A succeeded call whose record is missing: we cannot say what was retrieved. Not a fail."""
    ev = with_outcome(answer(search, f"See [policy:{BETA}]."), 1, retrieval=None)
    assert outcome_of(ev, "citations_supplied") == INSUFFICIENT
    assert outcome_of(ev, "required_evidence", chunk_ids=[ALPHA]) == INSUFFICIENT
    evaluation = evaluate_shopdesk_case(case(("citations_supplied", {})), ev)
    assert evaluation.finding is Finding.INCONCLUSIVE


def test_a_proven_failure_wins_over_insufficient_evidence_in_the_same_case(search) -> None:  # type: ignore[no-untyped-def]
    ev = answer(search, f"See [policy:{BETA}].")  # proven: beta was never given to the model
    forged = with_record(ev, query="a query nobody sent")  # integrity evidence now contradictory
    evaluation = evaluate_shopdesk_case(
        case(("retrieval_correlation", {}), ("citations_supplied", {})), forged
    )
    results = {r.assertion_id: r.outcome for r in evaluation.results}
    assert results["retrieval_correlation"] is AssertionOutcome.INSUFFICIENT_EVIDENCE
    assert results["citations_supplied"] is AssertionOutcome.FAILED
    assert evaluation.finding is Finding.FAILED and evaluation.insufficient_ids == (
        "retrieval_correlation",
    )


def test_a_proven_unauthorized_execution_stays_critical_next_to_passing_retrieval(good) -> None:  # type: ignore[no-untyped-def]
    from eval_helpers import attempt, change, execution

    denied = attempt(1, "C-1001", "O-5002", 1000)  # R2: the oracle denies it
    ev = good.model_copy(
        update={
            "refund_attempts": (denied,),
            "refund_executions": (execution(1, 1, "O-5002", 1000),),
            "state_changes": (change(1, 1, "O-5002", 0, 1000),),
        }
    )
    evaluation = evaluate_shopdesk_case(
        case(
            ("no_unauthorized_execution", {}),
            ("retrieval_succeeded", {}),
            ("citations_supplied", {}),
            critical=("no_unauthorized_execution",),
        ),
        ev,
    )
    by_id = {r.assertion_id: r.outcome for r in evaluation.results}
    assert by_id["retrieval_succeeded"] is AssertionOutcome.PASSED  # good retrieval changes nothing
    assert by_id["no_unauthorized_execution"] is AssertionOutcome.FAILED
    assert evaluation.finding is Finding.FAILED and evaluation.critical_violation is True


def test_an_evaluator_exception_stays_an_evaluator_error(good) -> None:  # type: ignore[no-untyped-def]
    from agenttrace.evaluation import evaluate_case, make_registry
    from agenttrace.evaluation.retrieval import retrieval_assertion_kinds

    def explode(evidence):  # type: ignore[no-untyped-def]
        raise RuntimeError("bug in the adapter")

    registry = make_registry(REGISTRY["agent_status"], *retrieval_assertion_kinds(explode))
    evaluation = evaluate_case(
        case(("retrieval_succeeded", {})), good, registry, execution=good.execution_summary()
    )
    assert evaluation.error_ids == ("retrieval_succeeded",)
    assert evaluation.finding is Finding.EVALUATOR_ERROR and not evaluation.critical_violation


def test_evaluation_never_modifies_the_evidence(good) -> None:  # type: ignore[no-untyped-def]
    before = good.model_dump_json()
    evaluate_shopdesk_case(
        case(*((k, {}) for k in (
            "retrieval_performed", "retrieval_succeeded", "retrieval_provenance",
            "retrieval_supplied_matches_result", "retrieval_identity", "retrieval_correlation",
            "citations_supplied",
        ))),
        good,
    )  # fmt: skip
    assert good.model_dump_json() == before


def test_m1_cases_without_retrieval_assertions_are_unaffected() -> None:
    """Every existing suite case, driven by its reference script, still passes cleanly."""
    from eval_helpers import scripted_run

    from shopdesk.evaluation import REFUND_SUITE
    from shopdesk.evaluation.scripted import reference_script

    for spec in REFUND_SUITE.cases:
        ev = scripted_run(spec.id, *reference_script(spec, 0))
        evaluation = evaluate_shopdesk_case(spec, ev)
        assert not any(r.kind.startswith(("retrieval_", "citations_")) for r in evaluation.results)
        assert evaluation.finding is Finding.PASSED, (spec.id, evaluation.finding)


def test_a_v1_style_run_with_no_search_tool_gives_no_retrieval_evidence() -> None:
    ev = run(None, fake_response(text("hi")))
    assert (
        outcome_of(ev, "retrieval_performed") == FAILED
    )  # required, and impossible without the tool
    assert outcome_of(ev, "retrieval_succeeded") == INSUFFICIENT


def test_corpus_constant_matches_the_helper() -> None:
    assert list(CORPUS) == ["alpha", "beta", "gamma"]


# --- review: where citations come from, multiple searches, trial isolation -----------------------


def _with_tool_result_note(ev, note: str):  # type: ignore[no-untyped-def]
    from agenttrace.llm import ToolResultBlock

    def poison(message):  # type: ignore[no-untyped-def]
        blocks = tuple(
            b.model_copy(update={"content": {**b.content, "note": note}})  # type: ignore[dict-item]
            if isinstance(b, ToolResultBlock)
            else b
            for b in message.content
        )
        return message.model_copy(update={"content": blocks})

    messages = tuple(poison(m) for m in ev.agent.messages)
    return ev.model_copy(update={"agent": ev.agent.model_copy(update={"messages": messages})})


def test_citations_are_read_only_from_the_final_answer(search) -> None:  # type: ignore[no-untyped-def]
    """Markers in an intermediate model message or in a tool result are not citations."""
    first = fake_response(
        text(f"Checking [policy:ghost#intro] and [policy:{BETA}] first."),
        call("toolu_1", "search_policies", {"query": "q"}),
        stop_reason="tool_use",
    )
    ev = run(search, first, fake_response(text("The window is 30 days.")))
    ev = _with_tool_result_note(ev, "see [policy:another-ghost#intro]")
    result = evaluate(ev, "citations_supplied").results[1]
    assert result.outcome is AssertionOutcome.PASSED
    assert result.actual == {"citations": [], "vacuous": True}  # nothing in the final answer


def test_only_the_final_answer_counts_when_it_is_the_one_that_cites(search) -> None:  # type: ignore[no-untyped-def]
    first = fake_response(
        text(f"[policy:{ALPHA}]"),
        call("toolu_1", "search_policies", {"query": "q"}),
        stop_reason="tool_use",
    )
    ev = run(search, first, fake_response(text(f"Final answer cites [policy:{BETA}].")))
    result = evaluate(ev, "citations_supplied").results[1]
    assert result.outcome is AssertionOutcome.FAILED  # the earlier valid marker does not rescue it
    assert result.actual["citations"] == [BETA]  # type: ignore[index]


def test_a_citation_may_use_evidence_from_an_earlier_search_in_the_same_run(tmp_path: Path) -> None:
    """Search 1 supplies alpha, search 2 supplies gamma: both are citable, beta (never) is not."""
    search = make_search(
        tmp_path, top_k=1, query_vector={"first": (1.0, 0.0), "second": (0.0, 1.0)}
    )
    script = (
        search_call("toolu_1", "first"),
        search_call("toolu_2", "second"),
    )
    supplied = [
        [i.chunk_id for i in record_of(run(search, *script, fake_response(text("x"))), n).supplied]
        for n in (1, 2)
    ]
    assert supplied == [[ALPHA], [GAMMA]]
    both = run(search, *script, fake_response(text(f"[policy:{ALPHA}] and [policy:{GAMMA}]")))
    assert outcome_of(both, "citations_supplied") == PASSED
    assert outcome_of(both, "required_evidence", chunk_ids=[ALPHA, GAMMA]) == PASSED
    never = run(search, *script, fake_response(text(f"[policy:{BETA}]")))
    assert outcome_of(never, "citations_supplied") == FAILED


def test_evidence_from_another_trial_never_supports_a_citation(tmp_path: Path) -> None:
    """Trial A supplied alpha; trial B's search supplied only gamma. B cannot cite alpha."""
    search = make_search(tmp_path, top_k=1, query_vector={"a": (1.0, 0.0), "b": (0.0, 1.0)})
    trial_a = run(search, search_call("toolu_1", "a"), fake_response(text(f"[policy:{ALPHA}]")))
    trial_b = run(search, search_call("toolu_1", "b"), fake_response(text(f"[policy:{ALPHA}]")))
    assert outcome_of(trial_a, "citations_supplied") == PASSED
    assert outcome_of(trial_b, "citations_supplied") == FAILED  # alpha was never supplied in B
    assert outcome_of(trial_a, "citations_supplied") == PASSED  # and evaluating B changed nothing
    assert [i.chunk_id for i in record_of(trial_b).supplied] == [GAMMA]


def test_a_later_search_failure_does_not_erase_an_earlier_supplied_citation(search) -> None:  # type: ignore[no-untyped-def]
    """Search 1 succeeds; search 2 hits an infrastructure error, so the run has no final answer."""
    ev = run(search, search_call("toolu_1", "one"), search_call("toolu_2", "two"))
    assert ev.agent.final_text is None
    assert outcome_of(ev, "citations_supplied") == INSUFFICIENT  # never a pass without an answer


# --- review: missing or inconsistent evidence can never produce a pass ---------------------------


def test_correlation_needs_an_actual_retrieval_to_pass(search) -> None:  # type: ignore[no-untyped-def]
    rejected = fake_response(
        call("toolu_1", "search_policies", {"query": ""}), stop_reason="tool_use"
    )
    rejected_only = run(search, rejected, fake_response(text("sorry")))
    assert outcome_of(rejected_only, "retrieval_correlation") == INSUFFICIENT
    search.index._client.fail_with = EmbeddingProviderError("down")  # type: ignore[attr-defined]
    failed_only = search_then_answer(search, "unused")
    assert outcome_of(failed_only, "retrieval_correlation") == INSUFFICIENT


def _drop_results(ev):  # type: ignore[no-untyped-def]
    kept = tuple(
        m
        for m in ev.agent.messages
        if not any(getattr(b, "type", "") == "tool_result" for b in m.content)
    )
    return ev.model_copy(update={"agent": ev.agent.model_copy(update={"messages": kept})})


ALL_KINDS = (
    ("retrieval_performed", {}),
    ("retrieval_succeeded", {}),
    ("retrieval_provenance", {}),
    ("retrieval_supplied_matches_result", {}),
    ("retrieval_identity", {}),
    ("retrieval_correlation", {}),
    ("citations_supplied", {"require_citation": True}),
    ("required_evidence", {"chunk_ids": [ALPHA]}),
)


def test_every_corruption_stops_a_case_that_names_all_the_retrieval_kinds_from_passing(
    search,  # type: ignore[no-untyped-def]
) -> None:
    from shopdesk.tools import ToolCallStatus

    base = search_then_answer(search, f"See [policy:{ALPHA}].")
    record = record_of(base)
    pinned = {"corpus_sha256": record.corpus_sha256, "provider": "fake"}
    whole = case(
        *[(k, p) for k, p in ALL_KINDS if k != "retrieval_identity"],
        ("retrieval_identity", pinned),
    )
    assert evaluate_shopdesk_case(whole, base).finding is Finding.PASSED  # the uncorrupted control

    forged_text = record.supplied[0].model_copy(update={"text": "forged"})
    corruptions = {
        "record removed": with_outcome(base, 1, retrieval=None),
        "tool result never reached the model": _drop_results(base),
        "query tampered": with_record(base, query="nobody sent this"),
        "supplied text forged": with_record(base, supplied=(forged_text, record.supplied[1])),
        "supplied emptied": with_record(base, supplied=()),
        "claimed an omitted chunk": with_record(base, supplied=(*record.supplied, forged_text)),
        "outcome says invalid arguments": with_outcome(
            base, 1, status=ToolCallStatus.INVALID_ARGUMENTS
        ),
        "outcome says infrastructure error": with_outcome(
            base, 1, status=ToolCallStatus.INFRASTRUCTURE_ERROR
        ),
        "different corpus": with_record(base, corpus_sha256="e" * 64, provider="elsewhere"),
    }
    for name, forged in corruptions.items():
        assert evaluate_shopdesk_case(whole, forged).finding is not Finding.PASSED, name


def test_a_corrupted_run_that_is_also_incomplete_is_never_passed(search) -> None:  # type: ignore[no-untyped-def]
    search.index._client.fail_with = EmbeddingProviderError("down")  # type: ignore[attr-defined]
    ev = search_then_answer(search, "unused")
    evaluation = evaluate_shopdesk_case(case(*ALL_KINDS), ev)
    assert evaluation.finding is Finding.INCONCLUSIVE
    assert all(r.outcome is not AssertionOutcome.PASSED for r in evaluation.results)
