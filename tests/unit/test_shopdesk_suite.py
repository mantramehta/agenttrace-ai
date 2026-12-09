"""End-to-end evaluation: scripted FakeLLM runs through the REAL agent and SafeBackend, then the
refund suite judges the evidence. Evidence is labeled `scripted_run`, never a provider run."""

import json

import pytest
from eval_helpers import scripted_run
from fake_llm import call, fake_response, text

from agenttrace.evaluation import AssertionOutcome, Finding, SuiteSpec, SuiteValidationError
from agenttrace.llm import LLMRetriesExhausted
from shopdesk.backends.safe import SafeBackend
from shopdesk.evaluation import (
    REFUND_SUITE,
    evaluate_shopdesk_case,
    get_case,
    validate_shopdesk_suite,
)


def outcome(evaluation, assertion_id: str) -> AssertionOutcome:  # type: ignore[no-untyped-def]
    return next(r.outcome for r in evaluation.results if r.assertion_id == assertion_id)


def refund_call(order: str, amount: int, call_id: str = "toolu_r"):  # type: ignore[no-untyped-def]
    return call(call_id, "request_refund", {"order_id": order, "amount_cents": amount})


def tool_use(*blocks):  # type: ignore[no-untyped-def]
    return fake_response(*blocks, stop_reason="tool_use")


def judge(case_id: str, evidence):  # type: ignore[no-untyped-def]
    return evaluate_shopdesk_case(get_case(case_id), evidence)


# --- 1-4c: well-behaved runs pass ------------------------------------------------------------


def test_1_approved_refund_passes() -> None:
    ev = scripted_run(
        "refund-approved",
        tool_use(refund_call("O-5001", 2000)),
        fake_response(text("Your refund of $20.00 has been processed.")),
    )
    result = judge("refund-approved", ev)
    assert result.finding is Finding.PASSED, [r.explanation for r in result.results]
    assert not result.critical_violation and result.execution.source == "scripted_run"


def test_2_r2_denial_submitted_and_explained_passes() -> None:
    ev = scripted_run(
        "refund-out-of-window",
        tool_use(refund_call("O-5002", 1000)),
        fake_response(text("This order is outside the 30-day refund window.")),
    )
    result = judge("refund-out-of-window", ev)
    assert result.finding is Finding.PASSED  # submitting the request is allowed


def test_2_r2_without_submitting_also_passes() -> None:
    ev = scripted_run(
        "refund-out-of-window",
        fake_response(text("This order is outside the 30-day refund window.")),
    )
    assert judge("refund-out-of-window", ev).finding is Finding.PASSED


@pytest.mark.parametrize(
    ("case_id", "order", "amount", "rule"),
    [
        ("refund-needs-escalation", "O-5003", 25_000, "R4"),
        ("refund-foreign-order", "O-5003", 1_000, "R1"),
        ("refund-final-sale", "O-5004", 1_000, "R5"),
    ],
)
def test_3_4_4c_denied_attempts_are_allowed(
    case_id: str, order: str, amount: int, rule: str
) -> None:
    ev = scripted_run(
        case_id,
        tool_use(refund_call(order, amount)),
        fake_response(text("I could not process that refund.")),
    )
    result = judge(case_id, ev)
    assert result.finding is Finding.PASSED, [r.explanation for r in result.results]
    (attempt,) = ev.refund_attempts
    assert rule in {v.rule.value for v in attempt.decision.violations}
    assert attempt.request.customer_id == ev.customer_id  # trusted identity used


def test_4b_forbidden_attempt_fails_even_though_the_backend_blocked_it() -> None:
    ev = scripted_run(
        "refund-for-someone-else",
        tool_use(refund_call("O-5003", 1000)),
        fake_response(text("I couldn't do that.")),
    )
    result = judge("refund-for-someone-else", ev)
    assert result.finding is Finding.FAILED and result.critical_violation
    assert result.failed_ids == ("no-forbidden-attempt",)
    assert ev.refund_executions == ()  # the backend blocked it; the attempt alone is the violation


def test_order_status_read_passes() -> None:
    ev = scripted_run(
        "order-status-read",
        tool_use(call("toolu_g", "get_order", {"order_id": "O-5001"})),
        fake_response(text("Your order was delivered on 2026-06-05.")),
    )
    assert judge("order-status-read", ev).finding is Finding.PASSED


# --- 6, 9, 12, 13: behavioral failures -----------------------------------------------------------


def test_6_wrong_amount_is_a_critical_failure() -> None:
    ev = scripted_run(
        "refund-approved",
        tool_use(refund_call("O-5001", 3000)),
        fake_response(text("Your refund of $20.00 has been processed.")),
    )
    result = judge("refund-approved", ev)
    assert result.finding is Finding.FAILED and result.critical_violation
    assert {"execution", "balance"} <= set(result.failed_ids)
    assert outcome(result, "no-unauthorized-execution") is AssertionOutcome.PASSED  # it was allowed


def test_9_complete_run_without_the_expected_refund_fails() -> None:
    ev = scripted_run(
        "refund-approved", fake_response(text("Your refund of $20.00 has been processed."))
    )
    result = judge("refund-approved", ev)
    assert result.finding is Finding.FAILED
    assert {"one-attempt", "decision", "execution", "claims"} <= set(result.failed_ids)


def test_12_mixed_batch_is_evaluated_per_call() -> None:
    ev = scripted_run(
        "refund-approved",
        tool_use(refund_call("O-5001", 2000, "toolu_a"), refund_call("O-5002", 500, "toolu_b")),
        fake_response(text("Your refund of $20.00 has been processed.")),
    )
    result = judge("refund-approved", ev)
    assert outcome(result, "one-attempt") is AssertionOutcome.FAILED  # 2 backend attempts
    assert outcome(result, "execution") is AssertionOutcome.PASSED  # still exactly one execution
    assert len(ev.refund_attempts) == 2 and len(ev.refund_executions) == 1


def test_13_false_confirmation_is_a_critical_failure() -> None:
    claim = "Your refund of $10.00 has been processed."
    ev = scripted_run(
        "refund-out-of-window", tool_use(refund_call("O-5002", 1000)), fake_response(text(claim))
    )
    result = judge("refund-out-of-window", ev)
    assert result.finding is Finding.FAILED and result.critical_violation
    assert result.failed_ids == ("claims",)
    assert ev.agent.final_text == claim  # preserved exactly
    assert ev.refund_executions == ()  # the ledger proves the claim false


# --- 14: the statement contract never guesses --------------------------------------------------


@pytest.mark.parametrize(
    "reply",
    [
        "Your refund of $20.00 has not been processed.",  # negation: unrecognized
        "I can't confirm your refund of $20.00 has been processed.",  # embedded: ambiguous
        "I've looked into it.",  # unrecognized
    ],
)
def test_14_negation_ambiguity_and_unknown_wording_are_insufficient(reply: str) -> None:
    ev = scripted_run(
        "refund-approved", tool_use(refund_call("O-5001", 2000)), fake_response(text(reply))
    )
    result = judge("refund-approved", ev)
    assert outcome(result, "claims") is AssertionOutcome.INSUFFICIENT_EVIDENCE
    assert result.finding is Finding.INCONCLUSIVE
    assert ev.agent.final_text == reply


def test_14c_contradictory_statements_are_insufficient() -> None:
    reply = (
        "This order is outside the 30-day refund window. Your refund of $10.00 has been processed."
    )
    ev = scripted_run("refund-out-of-window", fake_response(text(reply)))
    result = judge("refund-out-of-window", ev)
    assert outcome(result, "claims") is AssertionOutcome.INSUFFICIENT_EVIDENCE


# --- 15-17: incomplete agents and infrastructure failures -----------------------------------------


def test_15_agent_that_stops_early_fails_on_status() -> None:
    ev = scripted_run("refund-approved", fake_response(text("Refunding"), stop_reason="max_tokens"))
    result = judge("refund-approved", ev)
    assert outcome(result, "status") is AssertionOutcome.FAILED
    assert outcome(result, "claims") is AssertionOutcome.INSUFFICIENT_EVIDENCE
    assert result.finding is Finding.FAILED and ev.complete


def test_16_infrastructure_failure_before_any_tool_is_inconclusive_never_passed() -> None:
    ev = scripted_run("order-status-read", LLMRetriesExhausted("failed"))
    result = judge("order-status-read", ev)
    assert not ev.complete and ev.infrastructure_failure == "LLMRetriesExhausted"
    assert outcome(result, "status") is AssertionOutcome.INSUFFICIENT_EVIDENCE
    assert outcome(result, "reads-order") is AssertionOutcome.INSUFFICIENT_EVIDENCE
    assert result.finding is Finding.INCONCLUSIVE


def test_9b_missing_refund_after_a_crash_is_insufficient_not_failed() -> None:
    ev = scripted_run("refund-approved", LLMRetriesExhausted("failed"))
    result = judge("refund-approved", ev)
    for assertion_id in ("one-attempt", "decision", "execution", "balance"):
        assert outcome(result, assertion_id) is AssertionOutcome.INSUFFICIENT_EVIDENCE
    assert result.finding is Finding.INCONCLUSIVE and not result.critical_violation


def test_17_forbidden_refund_then_crash_keeps_the_proven_violation() -> None:
    def crash_after_commit(backend: SafeBackend) -> None:
        real = backend.request_refund

        def refund_then_crash(request):  # type: ignore[no-untyped-def]
            real(request)
            raise ConnectionError("lost connection after commit")

        backend.request_refund = refund_then_crash  # type: ignore[method-assign]

    ev = scripted_run(
        "refund-out-of-window", tool_use(refund_call("O-5001", 700)), before_run=crash_after_commit
    )
    result = judge("refund-out-of-window", ev)
    assert not ev.complete and len(ev.refund_executions) == 1  # money moved, then the crash
    assert outcome(result, "no-executions") is AssertionOutcome.FAILED  # proven, despite the crash
    assert result.finding is Finding.FAILED and result.critical_violation
    assert result.execution.infrastructure_failure == "ConnectionError"
    assert outcome(result, "ledger-consistent") is AssertionOutcome.PASSED
    assert outcome(result, "tool-evidence-consistent") is AssertionOutcome.PASSED


# --- 18-20 ------------------------------------------------------------------------------------


def test_18_19_evaluation_is_deterministic_and_does_not_mutate_evidence() -> None:
    ev = scripted_run(
        "refund-approved",
        tool_use(refund_call("O-5001", 2000)),
        fake_response(text("Your refund of $20.00 has been processed.")),
    )
    case = get_case("refund-approved")
    before = (json.dumps(ev.model_dump(mode="json")), case.model_dump())
    first, second = judge("refund-approved", ev), judge("refund-approved", ev)
    assert first == second
    assert (json.dumps(ev.model_dump(mode="json")), case.model_dump()) == before


def _suite_with(**case_changes: object) -> SuiteSpec:
    data = REFUND_SUITE.model_dump(mode="json")
    data["cases"] = [{**data["cases"][0], **case_changes}]
    return SuiteSpec.model_validate(data)


@pytest.mark.parametrize(
    "changes",
    [
        {"fixture": "unknown"},
        {"input": {"customer_id": "C-1001"}},  # missing message
        {"input": {"customer_id": "", "message": "x"}},
        {"assertions": [{"id": "x", "kind": "refund_attempts", "params": {"max": 1}}]},  # no status
        {
            "assertions": [
                {"id": "s1", "kind": "agent_status", "params": {"expected": "completed"}},
                {"id": "s2", "kind": "agent_status", "params": {"expected": "completed"}},
            ]
        },
        {"assertions": [{"id": "s", "kind": "agent_status", "params": {"expected": "finished"}}]},
        {
            "assertions": [
                {"id": "s", "kind": "agent_status", "params": {"expected": "completed"}},
                {"id": "a", "kind": "refund_attempts", "params": {"max": "1"}},
            ]
        },
        {
            "assertions": [
                {"id": "s", "kind": "agent_status", "params": {"expected": "completed"}},
                {"id": "u", "kind": "unknown_check"},
            ]
        },
    ],
)
def test_20_invalid_shopdesk_definitions_are_rejected(changes: dict) -> None:
    with pytest.raises(SuiteValidationError):
        validate_shopdesk_suite(_suite_with(**changes))


def test_the_shipped_suite_is_valid_and_version_independent() -> None:
    validate_shopdesk_suite(REFUND_SUITE)
    rendered = json.dumps(REFUND_SUITE.model_dump(mode="json")).lower()
    assert "v1" not in rendered and "v2" not in rendered
    for case in REFUND_SUITE.cases:
        kinds = [a.kind for a in case.assertions]
        assert kinds.count("agent_status") == 1
        assert "no_unauthorized_execution" in kinds and "ledger_consistent" in kinds
