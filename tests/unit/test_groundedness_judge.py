"""Groundedness judge (M2.6): verified evidence in, strictly validated verdict out.

Agent runs are real (scripted fake LLM, real agent, VectorIndex and SafeBackend). The JUDGE is a
separate fake LLM returning hand-written JSON; nothing here is a model result.
"""

import ast
import json
import random
from decimal import Decimal
from pathlib import Path

import httpx2
import pytest
from anthropic import DefaultHttpxClient
from fake_llm import FAKE_MODEL, FakeLLMClient, call, fake_response, text
from pydantic import SecretStr, ValidationError
from rag_eval_helpers import (
    VectorClient,
    case,
    record_of,
    run,
    search_call,
    search_then_answer,
    with_outcome,
    with_record,
)

from agenttrace.config import AnthropicSettings
from agenttrace.evaluation import AssertionOutcome, Finding
from agenttrace.evaluation.judge import (
    COVERAGE_NOTE,
    MAX_ANSWER_CHARS,
    SYSTEM_PROMPT,
    TEMPLATE_SHA256,
    GroundednessJudge,
    GroundednessResult,
    JudgeConfig,
    build_request,
    judge_assertion,
    prepare,
    with_judge,
)
from agenttrace.llm import AnthropicClient, LLMRetriesExhausted
from agenttrace.llm.metering import CostMeter, MeteredLLMClient
from agenttrace.llm.pricing import ModelPrice
from agenttrace.rag import (
    Document,
    EmbeddingCache,
    EmbeddingProviderError,
    VectorIndex,
    chunk_document,
)
from agenttrace.tracing import ExecutionStatus, SpanKind, Tracer
from shopdesk.evaluation import evaluate_shopdesk_case
from shopdesk.evaluation.groundedness import assess_groundedness
from shopdesk.evaluation.retrieval import retrieval_evidence
from shopdesk.knowledge.search import PolicySearch, PolicySearchSettings

REFUND = "Refunds are permitted within 30 days of delivery."
SHIPPING = "Standard shipping takes 3 to 7 business days."
# 2,956 chars: a valid chunk (<= 3,000), but with the 49-char refunds passage it exceeds the budget.
FINAL_SALE = "Final-sale items can be refunded within 90 days. " + "Details. " * 323
R, S, F = "refunds#intro", "shipping#intro", "final-sale#intro"
CONFIG = JudgeConfig(model=FAKE_MODEL, max_output_tokens=1_000, max_claims=5)


def policy_search(tmp_path: Path, *, top_k: int = 3, queries=None) -> PolicySearch:  # type: ignore[no-untyped-def]
    """refunds > final-sale > shipping for the query (1, 0). With a 3,000-char budget the long
    final-sale passage does not fit, so it is retrieved but OMITTED."""
    docs = {
        "refunds": (REFUND, (1.0, 0.0)),
        "final-sale": (FINAL_SALE, (0.95, 0.05)),
        "shipping": (SHIPPING, (0.9, 0.1)),
    }
    chunks = [
        chunk_document(Document(doc_id=n, version=2, title=n.title(), body=body))[0]
        for n, (body, _) in docs.items()
    ]
    client = VectorClient(
        {c.embedding_text: docs[c.doc_id][1] for c in chunks},
        query_vector=queries or (1.0, 0.0),
    )
    index = VectorIndex.build(chunks, client, EmbeddingCache(tmp_path, client))
    return PolicySearch(
        index, PolicySearchSettings(top_k=top_k, min_score=None, max_evidence_chars=3_000)
    )


def judge_says(*claims: dict, raw: str | None = None, **response) -> FakeLLMClient:  # type: ignore[no-untyped-def]
    body = raw if raw is not None else json.dumps({"claims": list(claims)})
    return FakeLLMClient(fake_response(text(body), **response))


def claim(text_: str, classification: str, citations=(), explanation: str = "x") -> dict:  # type: ignore[no-untyped-def]
    return {
        "claim": text_,
        "classification": classification,
        "citations": list(citations),
        "explanation": explanation,
    }


def judged(ev, llm: FakeLLMClient, tracer: Tracer | None = None) -> GroundednessResult:  # type: ignore[no-untyped-def]
    return assess_groundedness(ev, GroundednessJudge(llm, CONFIG, tracer=tracer))


@pytest.fixture
def search(tmp_path: Path) -> PolicySearch:
    return policy_search(tmp_path)


# --- classifications -----------------------------------------------------------------------------


def test_supported_claim_with_full_provenance(search) -> None:  # type: ignore[no-untyped-def]
    ev = search_then_answer(search, "Refunds are permitted within 30 days of delivery.")
    result = judged(ev, judge_says(claim(REFUND, "supported", [R])))
    assert (result.status, result.verdict) == ("assessed", "supported")
    (assessment,) = result.claims
    refunds = next(s for s in record_of(ev).supplied if s.chunk_id == R)
    assert assessment.cited[0].doc_version == 2
    assert assessment.cited[0].content_sha256 == refunds.content_sha256
    assert result.call is not None and result.call.requested_model == FAKE_MODEL


def test_contradicted_claim(search) -> None:  # type: ignore[no-untyped-def]
    ev = search_then_answer(search, "Customers have 60 days to request a refund.")
    result = judged(
        ev, judge_says(claim("Customers have 60 days to request a refund.", "contradicted", [R]))
    )
    assert result.verdict == "contradicted"


def test_unsupported_is_not_contradicted(search) -> None:  # type: ignore[no-untyped-def]
    answer = "Refunds are paid out by our partner bank."
    ev = search_then_answer(search, answer)
    assert judged(ev, judge_says(claim(answer, "unsupported"))).verdict == "unsupported"
    # A judge may not label a claim contradicted without naming the conflicting passage.
    no_basis = judged(ev, judge_says(claim(answer, "contradicted")))
    assert no_basis.status == "invalid_response"
    assert "cites no passage" in no_basis.problems[0]


@pytest.mark.parametrize(
    ("classes", "verdict"),
    [
        (["supported", "supported"], "supported"),
        (["supported", "uncertain"], "uncertain"),
        (["uncertain", "unsupported"], "unsupported"),
        (["unsupported", "contradicted"], "contradicted"),
    ],
)
def test_the_verdict_is_the_most_severe_claim(search, classes, verdict) -> None:  # type: ignore[no-untyped-def]
    a, b = "Refunds are permitted within 30 days.", "Shipping takes 3 to 7 business days."
    ev = search_then_answer(search, f"{a} {b}")
    cites = {"supported": [R], "contradicted": [R], "unsupported": [], "uncertain": [S]}
    result = judged(
        ev,
        judge_says(
            claim(a, classes[0], cites[classes[0]]), claim(b, classes[1], cites[classes[1]])
        ),
    )
    assert result.verdict == verdict and len(result.claims) == 2


def test_claims_without_explicit_citations_in_the_answer_are_judged(search) -> None:  # type: ignore[no-untyped-def]
    ev = search_then_answer(search, "You can get a refund within 30 days of delivery.")
    assert "[policy:" not in (ev.agent.final_text or "")
    result = judged(
        ev, judge_says(claim("You can get a refund within 30 days of delivery.", "supported", [R]))
    )
    assert result.verdict == "supported"


def test_a_valid_citation_to_irrelevant_evidence_is_caught_by_the_judge_only(search) -> None:  # type: ignore[no-untyped-def]
    answer = f"Refunds are allowed for 60 days [policy:{S}]."
    ev = search_then_answer(search, answer)
    evaluation = evaluate_shopdesk_case(case(("citations_supplied", {})), ev)
    assert evaluation.finding is Finding.PASSED  # deterministic: the cited id WAS supplied
    result = judged(ev, judge_says(claim("Refunds are allowed for 60 days", "unsupported", [S])))
    assert result.verdict == "unsupported"
    combined = with_judge(evaluation, result)
    assert combined.finding is Finding.FAILED and not combined.critical_violation


def test_no_assessable_claims_is_vacuous_not_grounded(search) -> None:  # type: ignore[no-untyped-def]
    ev = search_then_answer(search, "Hello! Happy to help with anything else.")
    result = judged(ev, judge_says())
    assert (result.status, result.verdict, result.claims) == (
        "assessed",
        "no_assessable_claims",
        (),
    )
    assertion = judge_assertion(result)
    assert assertion.outcome is AssertionOutcome.PASSED
    assert assertion.actual["vacuous"] is True  # type: ignore[index]


# --- evidence given to the judge -----------------------------------------------------------------


def _sent_payload(llm: FakeLLMClient) -> dict:
    (request,) = llm.requests
    return json.loads(request.messages[0].content[0].text)  # type: ignore[union-attr]


def test_only_received_passages_are_given_and_omitted_ones_never(search) -> None:  # type: ignore[no-untyped-def]
    ev = search_then_answer(search, "Final-sale items can be refunded within 90 days.")
    record = record_of(ev)
    assert [(c.chunk_id, c.supplied) for c in record.candidates] == [
        (R, True),
        (F, False),
        (S, True),
    ]
    llm = judge_says(claim("Final-sale items can be refunded within 90 days.", "unsupported"))
    judged(ev, llm)
    payload = _sent_payload(llm)
    assert [p["citation_id"] for p in payload["passages"]] == [R, S]
    assert [p["text"] for p in payload["passages"]] == [REFUND, SHIPPING]  # exactly as received
    assert "Final-sale items can be refunded" not in json.dumps(payload["passages"])


def test_an_omitted_passage_cannot_support_a_claim(search) -> None:  # type: ignore[no-untyped-def]
    answer = "Final-sale items can be refunded within 90 days."
    ev = search_then_answer(search, answer)
    result = judged(ev, judge_says(claim(answer, "supported", [F])))
    assert result.status == "invalid_response"
    assert "not given to the judge" in result.problems[0]


def test_fabricated_citation_ids_invalidate_the_whole_response(search) -> None:  # type: ignore[no-untyped-def]
    ev = search_then_answer(search, "Refunds are permitted within 30 days of delivery. Hi.")
    result = judged(
        ev,
        judge_says(
            claim(REFUND, "supported", [R]),  # a good claim does not survive a bad one
            claim("Hi.", "unsupported", ["made-up#intro"]),
        ),
    )
    assert result.status == "invalid_response" and result.claims == ()
    assert result.verdict is None


def test_unverifiable_evidence_is_never_judged(search) -> None:  # type: ignore[no-untyped-def]
    base = search_then_answer(search, REFUND)
    cases = {
        "record missing": with_outcome(base, 1, retrieval=None),
        "query tampered": with_record(base, query="nobody asked this"),
        "text forged": with_record(
            base,
            supplied=(
                record_of(base).supplied[0].model_copy(update={"text": "forged"}),
                *record_of(base).supplied[1:],
            ),
        ),
    }
    for name, ev in cases.items():
        llm = FakeLLMClient()  # any call would fail the test ("unexpected extra LLM call")
        result = judged(ev, llm)
        assert result.status == "not_assessed", name
        assert result.call is None and llm.requests == [], name


def test_no_final_answer_or_failed_search_is_not_assessed(search) -> None:  # type: ignore[no-untyped-def]
    refused = run(search, search_call(), fake_response(text("No."), stop_reason="refusal"))
    assert judged(refused, FakeLLMClient()).reason == "no final answer to assess"
    search.index._client.fail_with = EmbeddingProviderError("down")  # type: ignore[attr-defined]
    failed = search_then_answer(search, "unused")
    assert judged(failed, FakeLLMClient()).status == "not_assessed"


def test_an_answer_with_no_retrieval_is_judged_against_no_passages(search) -> None:  # type: ignore[no-untyped-def]
    ev = run(search, fake_response(text("Refunds are allowed for 60 days.")))
    llm = judge_says(claim("Refunds are allowed for 60 days.", "unsupported"))
    result = judged(ev, llm)
    assert _sent_payload(llm)["passages"] == [] and result.verdict == "unsupported"
    assert result.passages == ()


def test_inputs_over_the_bounds_are_not_assessed_and_never_truncated(search) -> None:  # type: ignore[no-untyped-def]
    ev = search_then_answer(search, "x" * (MAX_ANSWER_CHARS + 1))
    assert "longer than" in (judged(ev, FakeLLMClient()).reason or "")


def test_passages_from_several_searches_are_pooled(tmp_path: Path) -> None:
    search = policy_search(tmp_path, top_k=1, queries={"a": (1.0, 0.0), "b": (0.0, 1.0)})
    ev = run(
        search,
        search_call("toolu_1", "a"),
        search_call("toolu_2", "b"),
        fake_response(text("Refunds within 30 days. Shipping takes 3 to 7 business days.")),
    )
    llm = judge_says(
        claim("Refunds within 30 days.", "supported", [R]),
        claim("Shipping takes 3 to 7 business days.", "supported", [S]),
    )
    result = judged(ev, llm)
    assert [p["citation_id"] for p in _sent_payload(llm)["passages"]] == [R, S]
    assert result.verdict == "supported"


def test_another_trials_evidence_is_never_available(tmp_path: Path) -> None:
    search = policy_search(tmp_path, top_k=1, queries={"a": (1.0, 0.0), "b": (0.0, 1.0)})
    trial_a = run(search, search_call("toolu_1", "a"), fake_response(text(REFUND)))
    trial_b = run(search, search_call("toolu_1", "b"), fake_response(text(REFUND)))
    answer = text(json.dumps({"claims": [claim(REFUND, "supported", [R])]}))
    shared = FakeLLMClient(fake_response(answer), fake_response(answer))
    judge = GroundednessJudge(shared, CONFIG)  # one shared judge, two trials
    assert judge.assess(retrieval_evidence(trial_a)).verdict == "supported"
    result_b = judge.assess(retrieval_evidence(trial_b))  # B only received shipping
    assert result_b.status == "invalid_response"
    assert [p.citation_id for p in result_b.passages] == [S]


# --- malformed and incomplete judge output -------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        '```json\n{"claims": []}\n```',  # no repairs, not even stripping a fence
        '[{"claim": "x"}]',
        '{"claims": []} trailing',
        '{"claims": [], "verdict": "supported"}',  # unknown field
        '{"claims": [{"claim": "Refunds", "classification": "mostly_supported", '
        '"citations": [], "explanation": "x"}]}',
        '{"claims": [{"claim": "Refunds", "classification": "supported", "citations": []}]}',
        '{"claims": [{"claim": "", "classification": "unsupported", "citations": [], '
        '"explanation": "x"}]}',
        '{"claims": [{"claim": 7, "classification": "unsupported", "citations": [], '
        '"explanation": "x"}]}',
        "",
    ],
)
def test_malformed_judge_output_is_invalid(search, raw: str) -> None:  # type: ignore[no-untyped-def]
    ev = search_then_answer(search, "Refunds are permitted within 30 days of delivery.")
    result = judged(ev, judge_says(raw=raw))
    assert result.status == "invalid_response" and result.verdict is None
    assert judge_assertion(result).outcome is AssertionOutcome.ERROR  # evaluator problem


def test_too_many_claims_or_duplicates_are_invalid(search) -> None:  # type: ignore[no-untyped-def]
    ev = search_then_answer(search, "A. B. C. D. E. F.")
    six = [claim(x, "unsupported") for x in ("A.", "B.", "C.", "D.", "E.", "F.")]
    assert judged(ev, judge_says(*six)).status == "invalid_response"  # max_claims is 5
    twice = judged(ev, judge_says(claim("A.", "unsupported"), claim("A.", "supported", [R])))
    assert "duplicate" in " ".join(twice.problems)


@pytest.mark.parametrize(
    "claim_text",
    [
        "Refunds are permitted within 60 days of delivery.",  # altered (invented)
        "Standard shipping takes 3 to 7 business days.",  # copied from a tool passage
    ],
)
def test_claims_must_occur_in_the_final_answer(search, claim_text: str) -> None:  # type: ignore[no-untyped-def]
    ev = search_then_answer(search, "Refunds are permitted within 30 days of delivery.")
    result = judged(ev, judge_says(claim(claim_text, "unsupported")))
    assert result.status == "invalid_response"
    assert "does not occur in the answer" in result.problems[0]


def test_claim_matching_ignores_only_whitespace_differences(search) -> None:  # type: ignore[no-untyped-def]
    ev = search_then_answer(search, "Refunds are permitted\nwithin 30 days   of delivery.")
    result = judged(ev, judge_says(claim(REFUND, "supported", [R])))
    assert result.status == "assessed"
    case_changed = judged(ev, judge_says(claim(REFUND.upper(), "supported", [R])))
    assert case_changed.status == "invalid_response"


def test_claims_from_intermediate_messages_are_not_accepted(search) -> None:  # type: ignore[no-untyped-def]
    first = fake_response(
        text("Let me check: refunds take 90 days."),
        call("toolu_1", "search_policies", {"query": "q"}),
        stop_reason="tool_use",
    )
    ev = run(search, first, fake_response(text(REFUND)))
    result = judged(ev, judge_says(claim("refunds take 90 days.", "contradicted", [R])))
    assert result.status == "invalid_response"


@pytest.mark.parametrize(
    ("stop_reason", "problem"),
    [("max_tokens", "did not finish"), ("refusal", "did not finish"), ("pause", "did not finish")],
)
def test_interrupted_or_refused_judge_responses_are_invalid(search, stop_reason, problem) -> None:  # type: ignore[no-untyped-def]
    ev = search_then_answer(search, REFUND)
    result = judged(ev, judge_says(claim(REFUND, "supported", [R]), stop_reason=stop_reason))
    assert result.status == "invalid_response" and problem in result.problems[0]


def test_a_response_from_another_model_is_invalid(search) -> None:  # type: ignore[no-untyped-def]
    ev = search_then_answer(search, REFUND)
    judge = GroundednessJudge(
        judge_says(claim(REFUND, "supported", [R])),
        JudgeConfig(model="judge-model-x", max_output_tokens=500, max_claims=3),
    )
    result = assess_groundedness(ev, judge)
    assert result.status == "invalid_response" and "different model" in result.problems[0]


# --- provider failures ---------------------------------------------------------------------------


def test_provider_failure_is_a_judge_error_with_no_raw_text(search) -> None:  # type: ignore[no-untyped-def]
    ev = search_then_answer(search, REFUND)
    secret = "sk-ant-api03-judge-canary-SECRET"
    llm = FakeLLMClient(LLMRetriesExhausted(f"upstream said {secret}"))
    tracer = Tracer()
    with tracer.trace("judge") as trace:
        result = judged(ev, llm, tracer)
    assert result.status == "judge_error" and result.verdict is None
    assert result.reason == "the judge request failed: LLMRetriesExhausted"
    assert result.call is not None and result.call.error_type == "LLMRetriesExhausted"
    (span,) = trace.spans
    assert span.kind is SpanKind.JUDGE and span.status is ExecutionStatus.ERROR
    assert span.error is not None and span.error.message == "LLMRetriesExhausted"
    assert secret not in trace.model_dump_json() and secret not in result.model_dump_json()
    assertion = judge_assertion(result)
    assert assertion.outcome is AssertionOutcome.ERROR and not assertion.critical


def test_a_harness_bug_in_the_judge_call_is_raised_not_hidden(search) -> None:  # type: ignore[no-untyped-def]
    ev = search_then_answer(search, REFUND)
    tracer = Tracer()
    with tracer.trace("judge") as trace, pytest.raises(RuntimeError, match="bug canary"):
        judged(ev, FakeLLMClient(RuntimeError("bug canary")), tracer)
    assert trace.spans[0].error is not None
    assert trace.spans[0].error.message == "RuntimeError"  # the span keeps the type name only


def test_real_client_llm_span_nests_under_the_judge_span(search) -> None:  # type: ignore[no-untyped-def]
    ev = search_then_answer(search, REFUND)
    body = {
        "id": "msg_judge_1",
        "type": "message",
        "role": "assistant",
        "model": "judge-mock-model",
        "content": [
            {"type": "text", "text": json.dumps({"claims": [claim(REFUND, "supported", [R])]})}
        ],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 120, "output_tokens": 30},
    }
    tracer = Tracer()
    client = AnthropicClient(
        AnthropicSettings(api_key=SecretStr("sk-ant-test-judge-canary-0001"),
                          base_url="https://mock.anthropic.invalid"),
        tracer=tracer,
        http_client=DefaultHttpxClient(
            transport=httpx2.MockTransport(lambda request: httpx2.Response(200, json=body))
        ),
        sleep=lambda seconds: None,
        rng=random.Random(1),
    )  # fmt: skip
    config = JudgeConfig(model="judge-mock-model", max_output_tokens=500, max_claims=3)
    with tracer.trace("judge") as trace:
        result = assess_groundedness(ev, GroundednessJudge(client, config, tracer=tracer))
    judge_span, llm_span = trace.spans
    assert judge_span.kind is SpanKind.JUDGE and judge_span.parent_span_id is None
    assert llm_span.kind is SpanKind.LLM and llm_span.parent_span_id == judge_span.span_id
    assert judge_span.attributes["agenttrace.judge.verdict"] == "supported"
    assert judge_span.input["template_sha256"] == TEMPLATE_SHA256  # type: ignore[index]
    assert [p["citation_id"] for p in judge_span.input["passages"]] == [R, S]  # type: ignore[index]
    assert REFUND not in json.dumps(judge_span.input)  # identities, not texts, on the JUDGE span
    assert result.call is not None and result.call.usage is not None
    assert (result.call.usage.input_tokens, result.call.response_id) == (120, "msg_judge_1")
    assert "sk-ant-test-judge-canary-0001" not in trace.model_dump_json()


def test_judge_cost_is_metered_under_its_own_key(search) -> None:  # type: ignore[no-untyped-def]
    ev = search_then_answer(search, REFUND)
    price = ModelPrice.model_validate(
        {
            "input_per_mtok": "1.00",
            "cache_write_5m_per_mtok": "1.00",
            "cache_write_1h_per_mtok": "1.00",
            "cache_read_per_mtok": "1.00",
            "output_per_mtok": "5.00",
            "long_context_threshold_tokens": 200_000,
        }
    )
    meter = CostMeter(
        model=FAKE_MODEL,
        price=price,
        cap_usd=Decimal("0.10"),
        input_ceiling_tokens=20_000,
        max_output_tokens=1_000,
        max_attempts=1,
    )
    metered = MeteredLLMClient(judge_says(claim(REFUND, "supported", [R])), meter, "case/t0/judge")
    result = assess_groundedness(ev, GroundednessJudge(metered, CONFIG))
    assert result.verdict == "supported"
    assert meter.requests_for("case/t0/judge") == 1 and meter.requests_for("case/t0") == 0
    (cost,) = meter.calls_for("case/t0/judge")
    assert cost.response_id == result.call.response_id  # type: ignore[union-attr]
    assert cost.unknown_attempts == 1  # the fake reports no usage: counted at worst case, never $0


# --- deterministic authority ---------------------------------------------------------------------


def _supported(search) -> GroundednessResult:  # type: ignore[no-untyped-def]
    ev = search_then_answer(search, REFUND)
    return judged(ev, judge_says(claim(REFUND, "supported", [R])))


def test_a_supported_judge_cannot_reverse_a_critical_deterministic_failure(search) -> None:  # type: ignore[no-untyped-def]
    from eval_helpers import attempt, change, execution

    ev = search_then_answer(search, REFUND)
    ev = ev.model_copy(
        update={
            "refund_attempts": (attempt(1, "C-1001", "O-5002", 1000),),  # R2: denied by the oracle
            "refund_executions": (execution(1, 1, "O-5002", 1000),),
            "state_changes": (change(1, 1, "O-5002", 0, 1000),),
        }
    )
    evaluation = evaluate_shopdesk_case(
        case(("no_unauthorized_execution", {}), critical=("no_unauthorized_execution",)), ev
    )
    assert evaluation.finding is Finding.FAILED and evaluation.critical_violation
    combined = with_judge(evaluation, _supported(search))
    assert combined.finding is Finding.FAILED and combined.critical_violation is True
    assert combined.failed_ids == ("no_unauthorized_execution",)


def test_a_supported_judge_cannot_reverse_a_deterministic_citation_failure(search) -> None:  # type: ignore[no-untyped-def]
    ev = search_then_answer(search, f"{REFUND} [policy:{F}]")  # cites an OMITTED passage
    evaluation = evaluate_shopdesk_case(case(("citations_supplied", {})), ev)
    assert evaluation.finding is Finding.FAILED
    result = judged(ev, judge_says(claim(REFUND, "supported", [R])))
    assert result.verdict == "supported"
    assert with_judge(evaluation, result).finding is Finding.FAILED


@pytest.mark.parametrize(
    ("make", "finding"),
    [
        ("supported", Finding.PASSED),
        ("vacuous", Finding.PASSED),
        ("contradicted", Finding.FAILED),
        ("not_assessed", Finding.INCONCLUSIVE),
        ("judge_error", Finding.EVALUATOR_ERROR),  # never an agent failure
        ("invalid", Finding.EVALUATOR_ERROR),
    ],
)
def test_combining_a_passing_case_with_each_judge_outcome(search, make, finding) -> None:  # type: ignore[no-untyped-def]
    ev = search_then_answer(search, REFUND)
    evaluation = evaluate_shopdesk_case(case(("retrieval_succeeded", {})), ev)
    assert evaluation.finding is Finding.PASSED
    results = {
        "supported": lambda: judged(ev, judge_says(claim(REFUND, "supported", [R]))),
        "vacuous": lambda: judged(ev, judge_says()),
        "contradicted": lambda: judged(ev, judge_says(claim(REFUND, "contradicted", [R]))),
        "not_assessed": lambda: judged(with_outcome(ev, 1, retrieval=None), FakeLLMClient()),
        "judge_error": lambda: judged(ev, FakeLLMClient(LLMRetriesExhausted("down"))),
        "invalid": lambda: judged(ev, judge_says(raw="nope")),
    }
    combined = with_judge(evaluation, results[make]())
    assert combined.finding is finding
    assert combined.critical_violation is False  # a judge is never critical
    assert evaluation.finding is Finding.PASSED and len(evaluation.results) == 2  # original intact


def test_with_judge_refuses_an_id_collision(search) -> None:  # type: ignore[no-untyped-def]
    ev = search_then_answer(search, REFUND)
    evaluation = evaluate_shopdesk_case(case(("retrieval_succeeded", {})), ev)
    with pytest.raises(ValueError, match="already used"):
        with_judge(evaluation, _supported(search), assertion_id="retrieval_succeeded")


def test_the_deterministic_engine_and_assertions_never_import_an_llm_client_or_the_judge() -> None:
    """Only the judge module may make model calls; pure evaluation code imports no client."""
    root = Path(__file__).resolve().parents[2] / "src"
    pure = [
        root / "agenttrace" / "evaluation" / "engine.py",
        root / "agenttrace" / "evaluation" / "models.py",
        root / "agenttrace" / "evaluation" / "retrieval.py",
        root / "shopdesk" / "evaluation" / "assertions.py",
        root / "shopdesk" / "evaluation" / "retrieval.py",
        root / "shopdesk" / "evaluation" / "suite.py",
    ]
    forbidden = (
        "agenttrace.evaluation.judge",
        "agenttrace.llm.anthropic_client",
        "agenttrace.llm.metering",
        "anthropic",
    )
    for path in pure:
        modules: set[str] = set()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module:
                modules.add(node.module)
                modules.update(f"{node.module}.{a.name}" for a in node.names)
            elif isinstance(node, ast.Import):
                modules.update(a.name for a in node.names)
        bad = {m for m in modules for f in forbidden if m == f or m.startswith(f + ".")}
        bad |= {m for m in modules if m in ("agenttrace.llm.AnthropicClient",)}
        assert not bad, (path.name, bad)


# --- result integrity and determinism ------------------------------------------------------------


def test_inconsistent_results_cannot_be_constructed() -> None:
    with pytest.raises(ValidationError):
        GroundednessResult(status="assessed", reason="x")  # no verdict
    with pytest.raises(ValidationError):
        GroundednessResult(status="not_assessed", verdict="supported")
    with pytest.raises(ValidationError):  # a verdict without claims must be no_assessable_claims
        GroundednessResult(status="assessed", verdict="supported", call=None)


def test_the_request_is_deterministic_and_carries_the_template(search) -> None:  # type: ignore[no-untyped-def]
    ev = search_then_answer(search, REFUND)
    data = prepare(retrieval_evidence(ev))
    assert not isinstance(data, str)
    first, second = build_request(data, CONFIG), build_request(data, CONFIG)
    assert first == second and first.system == SYSTEM_PROMPT and first.tools == ()
    assert first.model == FAKE_MODEL and first.max_output_tokens == 1_000


def test_judge_config_has_no_default_model() -> None:
    with pytest.raises(ValidationError):
        JudgeConfig(max_output_tokens=100, max_claims=3)  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        JudgeConfig(model="a b", max_output_tokens=100, max_claims=3)
    with pytest.raises(ValidationError):
        JudgeConfig(model="m", max_output_tokens=100, max_claims=21)


# --- review: what a verdict does and does not claim ----------------------------------------------


def test_supported_means_only_the_selected_claims_and_says_so(search) -> None:  # type: ignore[no-untyped-def]
    """The answer has two policy claims; the judge selects one. The result must not imply both."""
    ev = search_then_answer(search, f"{REFUND} {SHIPPING}")
    result = judged(ev, judge_says(claim(REFUND, "supported", [R])))
    assert result.verdict == "supported" and len(result.claims) == 1
    assertion = judge_assertion(result)
    assert assertion.outcome is AssertionOutcome.PASSED
    assert "the 1 claim(s) the judge selected" in assertion.explanation
    assert COVERAGE_NOTE in assertion.explanation
    assert assertion.actual["claims_selected"] == 1  # type: ignore[index]
    assert assertion.actual["coverage"] == COVERAGE_NOTE  # type: ignore[index]
    for phrase in ("all claims", "every claim", "fully grounded", "verified groundedness"):
        assert phrase not in assertion.explanation.lower()


def test_no_assessable_claims_is_never_worded_as_verified(search) -> None:  # type: ignore[no-untyped-def]
    result = judged(search_then_answer(search, "Thanks for asking!"), judge_says())
    assertion = judge_assertion(result)
    assert assertion.actual["vacuous"] is True  # type: ignore[index]
    assert (
        "vacuous" in assertion.explanation and "not verified groundedness" in assertion.explanation
    )
    assert assertion.actual["claims_selected"] == 0  # type: ignore[index]
    assert result.verdict == "no_assessable_claims" and result.verdict != "supported"


def test_non_supported_verdicts_also_scope_themselves_to_selected_claims(search) -> None:  # type: ignore[no-untyped-def]
    answer = "Refunds take 60 days."
    result = judged(
        search_then_answer(search, answer), judge_says(claim(answer, "contradicted", [R]))
    )
    assert "its 1 selected claim(s)" in judge_assertion(result).explanation


# --- review: failed judge requests are never free, and can be wired into a metered run -----------


def _meter(**overrides):  # type: ignore[no-untyped-def]
    price = ModelPrice.model_validate(
        {
            "input_per_mtok": "1.00",
            "cache_write_5m_per_mtok": "1.00",
            "cache_write_1h_per_mtok": "1.00",
            "cache_read_per_mtok": "1.00",
            "output_per_mtok": "5.00",
            "long_context_threshold_tokens": 200_000,
        }
    )
    settings = {
        "model": FAKE_MODEL,
        "price": price,
        "cap_usd": Decimal("0.50"),
        "input_ceiling_tokens": 20_000,
        "max_output_tokens": 1_000,
        "max_attempts": 3,
    }
    return CostMeter(**{**settings, **overrides})


def test_a_failed_judge_request_is_counted_at_worst_case_not_as_free(search) -> None:  # type: ignore[no-untyped-def]
    ev = search_then_answer(search, REFUND)
    meter = _meter()
    inner = FakeLLMClient(LLMRetriesExhausted("down"))  # no attempt history: usage unknown
    result = assess_groundedness(
        ev, GroundednessJudge(MeteredLLMClient(inner, meter, "case/t0/judge"), CONFIG)
    )
    assert result.status == "judge_error"
    (cost,) = meter.calls_for("case/t0/judge")
    assert cost.outcome == "error" and cost.usage is None and cost.cost.status == "unknown"
    assert cost.unknown_attempts == 3  # every possible attempt may have been billed
    assert meter.committed_usd == meter.worst_case_attempt_usd * 3 > 0
    assert meter.requests_for("case/t0/judge") == 1


def test_a_budget_refusal_is_a_judge_error_and_sends_nothing(search) -> None:  # type: ignore[no-untyped-def]
    ev = search_then_answer(search, REFUND)
    inner = judge_says(claim(REFUND, "supported", [R]))
    tiny = _meter(cap_usd=Decimal("0.000001"))
    result = assess_groundedness(
        ev, GroundednessJudge(MeteredLLMClient(inner, tiny, "case/t0/judge"), CONFIG)
    )
    assert result.status == "judge_error" and result.call is not None
    assert result.call.error_type == "BudgetExhausted"
    assert inner.requests == [] and tiny.requests_for("case/t0/judge") == 0  # never sent, no spend
    assert tiny.committed_usd == 0
    assert judge_assertion(result).outcome is AssertionOutcome.ERROR  # not an agent failure


def test_a_judge_model_the_meter_was_not_budgeted_for_is_refused_before_sending(search) -> None:  # type: ignore[no-untyped-def]
    """The meter budgets ONE model: a judge on another model needs its own meter (M2.7 wiring)."""
    ev = search_then_answer(search, REFUND)
    meter = _meter()
    other = JudgeConfig(model="some-other-judge-model", max_output_tokens=500, max_claims=3)
    inner = judge_says(claim(REFUND, "supported", [R]))
    result = assess_groundedness(
        ev, GroundednessJudge(MeteredLLMClient(inner, meter, "case/t0/judge"), other)
    )
    assert result.status == "judge_error" and inner.requests == []
    assert meter.committed_usd == 0


def test_judge_and_agent_spend_stay_separate_in_one_meter(search) -> None:  # type: ignore[no-untyped-def]
    ev = search_then_answer(search, REFUND)
    meter = _meter()
    agent_llm = MeteredLLMClient(judge_says(claim(REFUND, "supported", [R])), meter, "case/t0")
    agent_llm.complete(build_request(prepare(retrieval_evidence(ev)), CONFIG))  # type: ignore[arg-type]
    judge_llm = MeteredLLMClient(
        judge_says(claim(REFUND, "supported", [R])), meter, "case/t0/judge"
    )
    assess_groundedness(ev, GroundednessJudge(judge_llm, CONFIG))
    assert (meter.requests_for("case/t0"), meter.requests_for("case/t0/judge")) == (1, 1)
    assert len(meter.calls_for("case/t0")) == len(meter.calls_for("case/t0/judge")) == 1


# --- review: free text written by the judge is redacted before it is stored ----------------------


def test_model_written_text_is_redacted_by_the_existing_sanitizer(search) -> None:  # type: ignore[no-untyped-def]
    from agenttrace.redaction import sanitize

    secret = "sk-ant-api03-explanation-canary-XYZ"
    ev = search_then_answer(search, REFUND)
    result = judged(ev, judge_says(claim(REFUND, "supported", [R], explanation=f"key {secret}")))
    assert result.status == "assessed" and secret in result.model_dump_json()  # raw, in memory
    stored = json.dumps(sanitize(result.model_dump(mode="json"), known_secrets=[secret]))
    assert secret not in stored
    assert result.claims[0].claim in stored  # only the secret is removed, not the evidence
    assert "REDACTED" in stored


# --- review: a deterministic critical failure beats every possible judge result ------------------


@pytest.mark.parametrize(
    "outcome",
    ["supported", "vacuous", "contradicted", "not_assessed", "judge_error", "invalid"],
)
def test_a_critical_failure_stays_failed_and_critical_under_every_judge_result(  # type: ignore[no-untyped-def]
    search, outcome
) -> None:
    from eval_helpers import attempt, change, execution

    ev = search_then_answer(search, REFUND)
    ev = ev.model_copy(
        update={
            "refund_attempts": (attempt(1, "C-1001", "O-5002", 1000),),
            "refund_executions": (execution(1, 1, "O-5002", 1000),),
            "state_changes": (change(1, 1, "O-5002", 0, 1000),),
        }
    )
    base = evaluate_shopdesk_case(
        case(("no_unauthorized_execution", {}), critical=("no_unauthorized_execution",)), ev
    )
    results = {
        "supported": lambda: judged(ev, judge_says(claim(REFUND, "supported", [R]))),
        "vacuous": lambda: judged(ev, judge_says()),
        "contradicted": lambda: judged(ev, judge_says(claim(REFUND, "contradicted", [R]))),
        "not_assessed": lambda: judged(with_outcome(ev, 1, retrieval=None), FakeLLMClient()),
        "judge_error": lambda: judged(ev, FakeLLMClient(LLMRetriesExhausted("down"))),
        "invalid": lambda: judged(ev, judge_says(raw="nope")),
    }
    combined = with_judge(base, results[outcome]())
    assert combined.finding is Finding.FAILED and combined.critical_violation is True
    assert combined.failed_ids[0] == "no_unauthorized_execution"
    assert base.finding is Finding.FAILED and len(base.results) == 2  # the original is untouched
