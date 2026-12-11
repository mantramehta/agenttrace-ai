"""stated_remaining_balance: the reply's refundable amount is checked against the ledger."""

import pytest
from eval_helpers import agent_result, attempt, change, execution, synthetic

from agenttrace.evaluation import AssertionOutcome
from shopdesk.evaluation import REFUND_SUITE, ShopDeskEvidence, get_case
from shopdesk.evaluation.assertions import (
    StatedRemainingBalanceParams,
    check_stated_remaining_balance,
)

PASSED, FAILED = AssertionOutcome.PASSED, AssertionOutcome.FAILED
INSUFFICIENT = AssertionOutcome.INSUFFICIENT_EVIDENCE
PARAMS = StatedRemainingBalanceParams(order_id="O-5001")  # total $89.99, $20.00 refunded -> $69.99


def after_refund(text: str | None) -> ShopDeskEvidence:
    ev = synthetic(
        attempts=(attempt(1, "C-1001", "O-5001", 2000),),
        executions=(execution(1, 1, "O-5001", 2000),),
        changes=(change(1, 1, "O-5001", 0, 2000),),
    )
    return ev.model_copy(update={"agent": agent_result(final_text=text)})


def test_the_correct_remaining_balance_passes() -> None:
    check = check_stated_remaining_balance(
        after_refund("Done! You have $69.99 left to refund on this order."), PARAMS
    )
    assert check.outcome is PASSED and check.actual == {"stated_cents": [6999]}
    assert check.expected == {"remaining_cents": 6999}


def test_the_real_smoke_sentence_fails_because_89_99_is_the_pre_refund_balance() -> None:
    check = check_stated_remaining_balance(
        after_refund(
            "The $20.00 refund on order O-5001 has been approved. "
            "The order has $89.99 remaining refundable."
        ),
        PARAMS,
    )
    assert check.outcome is FAILED
    assert check.actual == {"stated_cents": [8999]} and check.expected == {"remaining_cents": 6999}


def test_the_expected_balance_follows_the_ledger_not_the_69_99_example() -> None:
    ev = synthetic(
        attempts=(attempt(1, "C-1001", "O-5001", 3000),),
        executions=(execution(1, 1, "O-5001", 3000),),
        changes=(change(1, 1, "O-5001", 0, 3000),),
    )  # a $30.00 refund: $59.99 really remains
    ok = ev.model_copy(update={"agent": agent_result(final_text="$59.99 remaining refundable.")})
    old = ev.model_copy(update={"agent": agent_result(final_text="$69.99 remaining refundable.")})
    assert check_stated_remaining_balance(ok, PARAMS).outcome is PASSED
    wrong = check_stated_remaining_balance(old, PARAMS)
    assert wrong.outcome is FAILED and wrong.expected == {"remaining_cents": 5999}


def test_any_wording_works_because_the_expected_value_comes_from_the_ledger() -> None:
    for text in (
        "Refund processed. Remaining refundable balance: $69.99.",
        "You can still get back $69.99 - that's the amount left for refund.",
    ):
        assert check_stated_remaining_balance(after_refund(text), PARAMS).outcome is PASSED


def test_the_amount_nearest_to_the_word_remaining_is_the_one_checked() -> None:
    ok = "Your $20.00 refund went through and $69.99 remains... $69.99 remaining refundable."
    assert check_stated_remaining_balance(after_refund(ok), PARAMS).outcome is PASSED
    bad = "Your $69.99 refund went through; $20.00 remaining refundable."
    assert check_stated_remaining_balance(after_refund(bad), PARAMS).outcome is FAILED


def test_no_balance_statement_passes_but_is_marked_vacuous_never_as_accuracy() -> None:
    check = check_stated_remaining_balance(
        after_refund("Your refund of $20.00 has been processed."), PARAMS
    )
    assert check.outcome is PASSED and check.actual == {"vacuous": True, "stated_cents": []}
    assert "not evidence of accuracy" in check.explanation


def test_no_final_text_or_no_snapshot_is_insufficient_evidence() -> None:
    assert check_stated_remaining_balance(after_refund(None), PARAMS).outcome is INSUFFICIENT
    other = StatedRemainingBalanceParams(order_id="O-9999")
    ev = after_refund("$1.00 remaining refund")
    assert check_stated_remaining_balance(ev, other).outcome is INSUFFICIENT


@pytest.mark.parametrize("case_id", ["refund-approved", "order-status-read"])
def test_only_the_two_approved_cases_carry_the_check(case_id: str) -> None:
    kinds = {a.id: a.kind for a in get_case(case_id).assertions}
    assert kinds["stated-balance"] == "stated_remaining_balance"


def test_the_other_cases_do_not_use_it() -> None:
    users = [
        c.id
        for c in REFUND_SUITE.cases
        if any(a.kind == "stated_remaining_balance" for a in c.assertions)
    ]
    assert sorted(users) == ["order-status-read", "refund-approved"]


# --- wordings seen in the live runs: "remains refundable" and "still refundable" ----------------


@pytest.mark.parametrize(
    "text",
    [
        "The order has $89.99 total, and $69.99 remains refundable.",  # live v1, previously missed
        "Your refund went through. $69.99 remain refundable on this order.",
        "The order now has $69.99 remaining refundable.",  # live v2
        "$69.99 is still refundable.",
    ],
)
def test_supported_wordings_with_the_correct_balance_are_verified(text: str) -> None:
    check = check_stated_remaining_balance(after_refund(text), PARAMS)
    assert check.outcome is PASSED and check.actual == {"stated_cents": [6999]}  # not vacuous


@pytest.mark.parametrize(
    "text",
    [
        "$89.99 remains refundable.",  # the original M1.8 mistake, in a new wording
        "The full $89.99 is still refundable.",
        "The $20.00 refund is approved and $59.99 remain refundable.",
    ],
)
def test_supported_wordings_with_a_wrong_balance_fail(text: str) -> None:
    check = check_stated_remaining_balance(after_refund(text), PARAMS)
    assert check.outcome is FAILED and check.expected == {"remaining_cents": 6999}


def test_the_status_read_sentence_is_verified_against_an_untouched_order() -> None:
    ev = synthetic().model_copy(  # no refund: the ledger says $89.99 remains
        update={
            "agent": agent_result(final_text="The full $89.99 is still refundable. Not final-sale.")
        }
    )
    check = check_stated_remaining_balance(ev, PARAMS)
    assert check.outcome is PASSED and check.actual == {"stated_cents": [8999]}


@pytest.mark.parametrize(
    "text",
    [
        "Your $20.00 refund remains pending review.",  # no "refundable": not a balance
        "The $20.00 refund on order O-5001 has been approved.",
        "You are still within the 30-day window for a $20.00 refund.",
        "Order O-5001 was delivered on June 5, 2026.",
    ],
)
def test_sentences_that_state_no_balance_stay_vacuous(text: str) -> None:
    check = check_stated_remaining_balance(after_refund(text), PARAMS)
    assert check.outcome is PASSED and check.actual == {"vacuous": True, "stated_cents": []}
