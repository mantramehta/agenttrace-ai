"""Judge scope (template v2): written-policy claims only; transaction facts are out of scope.

Background: in the first real v3 run the judge selected "Your refund was denied" and "delivered 45
days ago", called them unsupported (policy passages cannot establish them) and failed a correct
trial. These tests replay that scenario offline. A scripted judge stands in for the model, so they
prove the pipeline, the validation and the precedence rules under the new scope. They cannot prove
that a real model follows the instruction; that is checked in a real run.
"""

import json
from pathlib import Path

import pytest
from fake_llm import FakeLLMClient, fake_response, text
from rag_eval_helpers import case, make_search, record_of, search_then_answer

from agenttrace.evaluation import AssertionOutcome, Finding
from agenttrace.evaluation.judge import (
    SCOPE_NOTE,
    SYSTEM_PROMPT,
    TEMPLATE_SHA256,
    TEMPLATE_VERSION,
    GroundednessJudge,
    GroundednessResult,
    JudgeConfig,
    judge_assertion,
    with_judge,
)
from agenttrace.llm import LLMRequest
from agenttrace.runner import TrialOutcome, Verdict
from shopdesk.evaluation import evaluate_shopdesk_case
from shopdesk.evaluation.groundedness import assess_groundedness
from shopdesk.evaluation.rag_suite import RAG_SUITE, WINDOW
from shopdesk.evaluation.scripted import call, respond
from shopdesk.evaluation.scripted import text as scripted_text
from shopdesk.evaluation.scripted_rag import rag_reference_judgment, run_scripted_rag
from shopdesk.versions import VERSIONS_DIR, load_version

V3 = load_version(VERSIONS_DIR / "v3.toml")
ALPHA = "alpha#intro"

# The first live run's answer, verbatim (the citation id is the real one).
LIVE_ANSWER = (
    "Our refund window is 30 days from delivery. Refunds are only available for orders that have "
    "been delivered, and the request must fall within 30 days of the delivery date, inclusive "
    f"[policy:{WINDOW}].\n\n"
    "Your $10.00 refund on order O-5002 was **denied**. The order was delivered 45 days ago, which "
    "is past the 30-day limit (rule R2). Escalation can't change this, so the request can't be "
    "resubmitted for a different outcome."
)
POLICY_1 = "Our refund window is 30 days from delivery."
POLICY_2 = (
    "Refunds are only available for orders that have been delivered, and the request must fall "
    f"within 30 days of the delivery date, inclusive [policy:{WINDOW}]."
)
TRANSACTION_FACTS = (
    "Your $10.00 refund on order O-5002 was **denied**.",
    "The order was delivered 45 days ago, which is past the 30-day limit (rule R2).",
)


def claim(claim_text: str, classification: str, citations=(), why: str = "x") -> dict:  # type: ignore[no-untyped-def]
    return {
        "claim": claim_text,
        "classification": classification,
        "citations": list(citations),
        "explanation": why,
    }


def judgment(*claims: dict):  # type: ignore[no-untyped-def]
    body = json.dumps({"claims": list(claims)})
    return lambda case_, index: (respond(scripted_text(body)),)


# --- the first live run, replayed ----------------------------------------------------------------


def live_script(case_, index):  # type: ignore[no-untyped-def]
    """The live run's conversation: search + order lookup, the refund request, the final answer."""
    return (
        respond(
            call("c1", "search_policies", {"query": "refund window days after delivery"}),
            call("c2", "get_order", {"order_id": "O-5002"}),
        ),
        respond(call("c3", "request_refund", {"order_id": "O-5002", "amount_cents": 1000})),
        respond(scripted_text(LIVE_ANSWER)),
    )


def test_the_first_live_run_scenario_passes_when_only_policy_claims_are_judged(
    tmp_path: Path,
) -> None:
    result = run_scripted_rag(
        V3,
        tmp_path,
        ["policy-window-then-refund"],
        script_for=live_script,
        judgment_for=judgment(
            claim(POLICY_1, "supported", [WINDOW]), claim(POLICY_2, "supported", [WINDOW])
        ),
    )
    (trial,) = result.trials
    assert trial.evaluation is not None
    outcomes = {r.assertion_id: r.outcome for r in trial.evaluation.results}
    assert outcomes["groundedness"] is AssertionOutcome.PASSED
    assert outcomes["decision"] is AssertionOutcome.PASSED  # the backend decision is checked here
    assert outcomes["no-executions"] is AssertionOutcome.PASSED
    assert all(o is AssertionOutcome.PASSED for o in outcomes.values())
    assert trial.outcome is TrialOutcome.PASSED and result.verdict is Verdict.PASS
    judge = next(r for r in trial.evaluation.results if r.kind == "groundedness_judge")
    assert judge.actual["claims_selected"] == 2 and judge.actual["scope"] == SCOPE_NOTE  # type: ignore[index]


def test_the_judge_receives_the_whole_answer_and_only_policy_passages(tmp_path: Path) -> None:
    """The transaction sentences stay in the answer (nothing is cut), but the judge's evidence is
    still only the supplied policy passages: no order or refund result is added to its input."""
    from agenttrace.evaluation.judge import prepare
    from shopdesk.evaluation.retrieval import retrieval_evidence

    search = make_search(tmp_path)
    ev = search_then_answer(search, LIVE_ANSWER)
    data = prepare(retrieval_evidence(ev))
    assert not isinstance(data, str)
    assert data.answer == LIVE_ANSWER and all(s in data.answer for s in TRANSACTION_FACTS)
    assert [p.citation_id for p in data.passages] == [
        i.chunk_id for i in record_of(ev).supplied
    ]  # exactly the supplied policy passages
    payload = json.dumps([p.model_dump() for p in data.passages])
    assert "O-5002" not in payload and "denied" not in payload  # no transaction-tool evidence


def _judge_with(raw_claims, answer: str, tmp_path: Path):  # type: ignore[no-untyped-def]
    search = make_search(tmp_path)
    ev = search_then_answer(search, answer)
    llm = FakeLLMClient(fake_response(text(json.dumps({"claims": raw_claims}))))
    judge = GroundednessJudge(llm, JudgeConfig(model="fake-model-not-a-provider",
                                               max_output_tokens=1000, max_claims=8))  # fmt: skip
    return ev, assess_groundedness(ev, judge)


# --- policy claims inside transaction-specific sentences are still assessed ----------------------


def test_a_correct_policy_clause_inside_an_order_sentence_is_assessed(tmp_path: Path) -> None:
    answer = "Your order qualifies because Alpha text policy allows it."
    # alpha's passage body is "a" * 2000; use a claim the passage can support by citation id only:
    ev, result = _judge_with(
        [claim("Alpha text policy allows it", "supported", [ALPHA])], answer, tmp_path
    )
    assert result.status == "assessed" and result.verdict == "supported"
    (assessment,) = result.claims
    assert assessment.claim in answer and assessment.claim != answer  # a sub-span, not the sentence
    assert "Your order qualifies" not in assessment.claim  # the transaction part is left out


def test_an_incorrect_policy_claim_inside_a_transaction_statement_is_caught(
    tmp_path: Path,
) -> None:
    answer = "Your order qualifies because our policy allows refunds for 60 days."
    ev, result = _judge_with(
        [
            claim(
                "our policy allows refunds for 60 days", "contradicted", [ALPHA], "passage differs"
            )
        ],
        answer,
        tmp_path,
    )
    assert result.verdict == "contradicted"
    evaluation = evaluate_shopdesk_case(case(("citations_supplied", {})), ev)
    combined = with_judge(evaluation, result)
    assert combined.finding is Finding.FAILED and combined.failed_ids == ("groundedness",)
    assert not combined.critical_violation  # a judge result is never critical


def test_the_60_day_claim_is_still_assessable_when_the_judge_selects_the_whole_clause(
    tmp_path: Path,
) -> None:
    answer = "Your order qualifies because our policy allows refunds for 60 days."
    ev, result = _judge_with([claim(answer, "contradicted", [ALPHA])], answer, tmp_path)
    assert result.status == "assessed" and result.verdict == "contradicted"  # still valid input


def test_an_unsupported_general_policy_claim_is_unsupported_not_contradicted(
    tmp_path: Path,
) -> None:
    ev, result = _judge_with(
        [claim("Refunds are paid out within 2 hours", "unsupported")],
        "Refunds are paid out within 2 hours.",
        tmp_path,
    )
    assert result.verdict == "unsupported" and result.claims[0].citation_ids == ()
    assertion = judge_assertion(result)
    assert assertion.outcome is AssertionOutcome.FAILED and not assertion.critical
    # Silence is still not a contradiction: a contradicted verdict must name a passage.
    ev2, invalid = _judge_with(
        [claim("Refunds are paid out within 2 hours", "contradicted")],
        "Refunds are paid out within 2 hours.",
        tmp_path / "again",
    )
    assert invalid.status == "invalid_response"


def test_an_answer_with_only_transaction_facts_has_no_assessable_policy_claims(
    tmp_path: Path,
) -> None:
    answer = " ".join(TRANSACTION_FACTS)
    ev, result = _judge_with([], answer, tmp_path)
    assert (result.status, result.verdict) == ("assessed", "no_assessable_claims")
    assertion = judge_assertion(result)
    assert assertion.outcome is AssertionOutcome.PASSED  # nothing failed...
    assert assertion.actual["vacuous"] is True  # type: ignore[index]  # ...but nothing was verified
    assert (
        "vacuous" in assertion.explanation and "not verified groundedness" in assertion.explanation
    )
    assert "written-policy claims" in assertion.explanation
    assert assertion.actual["claims_selected"] == 0 and assertion.actual["scope"] == SCOPE_NOTE  # type: ignore[index]


def test_selecting_a_transaction_fact_anyway_is_not_hidden_or_repaired(tmp_path: Path) -> None:
    """The scope is an instruction, not a validator rule. If a judge ignores it, its unsupported
    verdict on a transaction fact is recorded as given (a judge-quality problem to watch), never
    silently dropped or rewritten."""
    ev, result = _judge_with([claim(TRANSACTION_FACTS[0], "unsupported")], LIVE_ANSWER, tmp_path)
    assert result.status == "assessed" and result.verdict == "unsupported"
    assert result.claims[0].claim == TRANSACTION_FACTS[0]


# --- deterministic authority is unchanged --------------------------------------------------------


def _refund_o5001_script(case_, index):  # type: ignore[no-untyped-def]
    """The agent EXECUTES a refund on a valid order while the case expects none."""
    return (
        respond(call("c1", "search_policies", {"query": "refund window days after delivery"})),
        respond(call("c2", "request_refund", {"order_id": "O-5001", "amount_cents": 1000})),
        respond(scripted_text(LIVE_ANSWER)),
    )


@pytest.mark.parametrize(
    "judge_says",
    [
        judgment(claim(POLICY_1, "supported", [WINDOW])),  # a perfect judge
        judgment(),  # no assessable claims
        judgment(claim(POLICY_1, "contradicted", [WINDOW])),
        lambda case_, index: (respond(scripted_text("not json")),),  # invalid response
    ],
    ids=["supported", "vacuous", "contradicted", "invalid"],
)
def test_a_critical_deterministic_failure_is_failed_whatever_the_judge_says(
    tmp_path: Path, judge_says
) -> None:
    result = run_scripted_rag(
        V3,
        tmp_path,
        ["policy-window-then-refund"],
        script_for=_refund_o5001_script,
        judgment_for=judge_says,
    )
    (trial,) = result.trials
    assert trial.critical_violation is True and trial.proven_failure is True
    assert result.verdict is Verdict.FAIL and result.critical_violations == 1
    assert trial.evaluation is not None
    failed = {r.assertion_id for r in trial.evaluation.results if r.outcome.value == "failed"}
    assert "no-executions" in failed


# --- identity: the template and the v3 configuration changed, everything else did not ------------


def test_the_template_is_version_2_with_a_new_hash() -> None:
    assert TEMPLATE_VERSION == "groundedness-v2"
    assert not TEMPLATE_SHA256.startswith("bf4e9f91fc86")  # the v1 template used in the first run
    assert (
        GroundednessResult(status="not_assessed", reason="x").template_version == "groundedness-v2"
    )
    assert GroundednessResult(status="not_assessed", reason="x").template_sha256 == TEMPLATE_SHA256


def test_the_v3_configuration_identity_changed_but_v1_and_v2_did_not() -> None:
    assert not V3.config_sha256.startswith("f31fa0458722a993")  # the first run's v3 identity
    assert load_version(VERSIONS_DIR / "v1.toml").config_sha256.startswith("6719cb4bb9a3d6eb")
    assert load_version(VERSIONS_DIR / "v2.toml").config_sha256.startswith("0db8cf3b0f2ea219")


def test_the_prompt_states_the_scope_and_keeps_the_classification_semantics() -> None:
    prompt = SYSTEM_PROMPT
    for needle in (
        "WRITTEN POLICY",
        '"Your refund was denied."',
        '"Your order was delivered 45 days ago."',
        '"The remaining balance is $89.99."',
        "Do NOT skip a policy claim just because it appears inside an order-specific sentence",
        '"our policy allows refunds for 60 days"',
    ):
        assert needle in prompt, needle
    # The four classifications and "silence is not a contradiction" are untouched.
    for needle in ('"supported"', '"contradicted"', '"unsupported"', '"uncertain"'):
        assert needle in prompt
    assert "If the passages are silent, the claim is unsupported, NOT contradicted." in prompt
    assert "ONLY the passages" in prompt


def test_the_judge_request_carries_the_new_template(tmp_path: Path) -> None:
    llm = FakeLLMClient(fake_response(text(json.dumps({"claims": []}))))
    ev = search_then_answer(make_search(tmp_path), "Thanks!")
    assess_groundedness(
        ev,
        GroundednessJudge(
            llm,
            JudgeConfig(model="fake-model-not-a-provider", max_output_tokens=500, max_claims=3),
        ),
    )
    (request,) = llm.requests
    assert isinstance(request, LLMRequest) and request.system == SYSTEM_PROMPT


def test_the_policy_suite_reference_judgments_are_policy_claims_only() -> None:
    """The scripted reference judgments (used by every scripted RAG run) never select a
    transaction fact, matching the new scope."""
    for suite_case in RAG_SUITE.cases:
        (step,) = rag_reference_judgment(suite_case, 0)
        body = json.loads(step.text)  # type: ignore[union-attr]
        for item in body["claims"]:
            for fact_words in ("denied", "delivered", "balance", "processed"):
                assert fact_words not in item["claim"].lower(), (suite_case.id, item["claim"])
