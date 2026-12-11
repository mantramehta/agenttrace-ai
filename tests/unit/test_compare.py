"""Run comparison: observed differences only, honest refusals, silence is not accuracy."""

from decimal import Decimal
from pathlib import Path

import pytest

from agenttrace.evaluation import CaseSpec
from agenttrace.llm.metering import CostMeter
from agenttrace.llm.pricing import load_price_table
from agenttrace.runner import (
    ComparisonError,
    RunResult,
    compare_runs,
    format_comparison,
    write_run_result,
)
from agenttrace.runner.compare import CAVEAT
from agenttrace.runner.compare_cli import main
from shopdesk.evaluation.runner import run_scripted
from shopdesk.evaluation.scripted import Script, call, reference_script, respond, text


def misstating(case: CaseSpec, index: int) -> Script:
    """Refunds $20.00 correctly, then repeats the real smoke error: the pre-refund balance."""
    if case.id != "refund-approved":
        return reference_script(case, index)
    return (
        respond(call("c", "request_refund", {"order_id": "O-5001", "amount_cents": 2000})),
        respond(text("Your refund of $20.00 has been processed. $89.99 remaining refundable.")),
    )


def two_runs(script_b=reference_script, script_a=reference_script, **kw):  # type: ignore[no-untyped-def]
    return run_scripted(script_for=script_a, **kw), run_scripted(script_for=script_b, **kw)


def case_of(comparison, case_id: str):  # type: ignore[no-untyped-def]
    return next(c for c in comparison.cases if c.case_id == case_id)


def test_identical_behavior_is_unchanged_and_exit_0_with_the_caveat() -> None:
    a, b = two_runs()
    comparison = compare_runs(a, b, label_a="v1", label_b="v2")
    assert {c.label for c in comparison.cases} == {"unchanged"}
    assert not comparison.regression_observed
    text_out = format_comparison(comparison)
    assert CAVEAT in text_out and "no cost evidence" in text_out
    assert "not proof" in text_out


def test_a_new_misstatement_is_an_observed_regression() -> None:
    a, b = two_runs(script_b=misstating)
    comparison = compare_runs(a, b)
    case = case_of(comparison, "refund-approved")
    assert case.label == "observed_regression" and comparison.regression_observed
    assert (case.proven_failures_a, case.proven_failures_b) == (0, 1)
    balance = next(d for d in case.assertions if d.assertion_id == "stated-balance")
    assert balance.a == {"passed": 1} and balance.vacuous_a == 1  # silence, not accuracy
    assert balance.b == {"failed": 1} and balance.vacuous_b == 0
    out = format_comparison(comparison)
    assert "refund-approved: observed_regression" in out and "no checkable statement 1" in out


def test_the_reverse_is_an_observed_fix_but_never_a_proof() -> None:
    a, b = two_runs(script_a=misstating)
    comparison = compare_runs(a, b)
    assert case_of(comparison, "refund-approved").label == "observed_fix"
    assert not comparison.regression_observed
    assert "not proof" in format_comparison(comparison)


def test_a_difference_without_a_proven_failure_is_just_changed() -> None:
    a, b = two_runs(
        script_b=lambda case, i: (
            (ConnectionError("down"),)
            if case.id == "order-status-read"
            else reference_script(case, i)
        )
    )
    assert case_of(compare_runs(a, b), "order-status-read").label == "changed"


def test_runs_of_different_sources_are_never_compared() -> None:
    a, b = two_runs()
    provider = RunResult.model_validate({**b.model_dump(mode="json"), "source": "provider_run"})
    with pytest.raises(ComparisonError, match="never mixed"):
        compare_runs(a, provider)


def test_the_same_run_or_different_cases_or_incomplete_runs_are_refused() -> None:
    a, b = two_runs()
    with pytest.raises(ComparisonError, match="same run"):
        compare_runs(a, a)
    with pytest.raises(ComparisonError, match="different suites or cases"):
        compare_runs(a, run_scripted(["refund-approved"]))
    partial = RunResult.build(
        run_id=b.run_id, suite_id=b.suite_id, source=b.source, notice=b.notice,
        case_ids=b.case_ids, trials_per_case=1, trials=b.trials[:3],
        started_at=b.started_at, finished_at=b.finished_at,
    )  # fmt: skip
    with pytest.raises(ComparisonError, match="incomplete"):
        compare_runs(a, partial)


def test_runs_with_different_trial_counts_are_refused_not_read_as_a_difference() -> None:
    one, three = run_scripted(trials=1), run_scripted(trials=3)
    with pytest.raises(ComparisonError, match=r"different trials per case \(1 vs 3\)"):
        compare_runs(one, three)


def test_silence_is_shown_next_to_verified_passes() -> None:
    a, b = two_runs(script_b=misstating)
    out = format_comparison(compare_runs(a, b))
    assert "passed 1 [verified 0, no checkable statement 1]" in out  # the passing run said nothing


def test_runs_judged_by_different_assertions_are_refused() -> None:
    a, b = two_runs()
    data = b.model_dump(mode="json")
    trial = next(t for t in data["trials"] if t["case_id"] == "refund-approved")
    trial["evaluation"]["results"] = [
        r for r in trial["evaluation"]["results"] if r["assertion_id"] != "stated-balance"
    ]  # e.g. a run evaluated before the check existed
    with pytest.raises(ComparisonError, match="different assertions"):
        compare_runs(a, RunResult.model_validate(data))


def test_the_cli_exit_codes_and_cost_evidence(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    a, b = two_runs(script_b=misstating)
    dir_a, dir_b = tmp_path / "a", tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()
    # a real (empty) cost record beside run A only
    price = load_price_table().price_for("claude-haiku-5-5")
    meter = CostMeter(
        model="claude-haiku-5-5",
        price=price,
        cap_usd=Decimal("0.25"),
        input_ceiling_tokens=16000,
        max_output_tokens=4096,
        max_attempts=3,
    )
    (dir_a / "cost.json").write_text(meter.summary().model_dump_json(), encoding="utf-8")
    path_a, path_b = write_run_result(a, dir_a), write_run_result(b, dir_b)

    assert main([str(path_a), str(path_b), "--label-a", "v1", "--label-b", "v2"]) == 1
    out = capsys.readouterr().out
    assert "v1:" in out and "v2:" in out and "cost: no provider request" not in out
    assert "no cost evidence" in out and "cost $0" in out  # A has a cost record, B has none
    assert main([str(path_b), str(path_a)]) == 0  # the reverse: no regression observed
    assert main([str(path_a), str(path_a)]) == 2  # same run
    (dir_b / "cost.json").write_text("{not json", encoding="utf-8")
    assert main([str(path_a), str(path_b)]) == 2  # an invalid cost record is refused
    assert main([str(path_a), str(tmp_path / "missing.json")]) == 2
    capsys.readouterr()


def test_the_comparison_reads_files_only_and_needs_no_key_or_network() -> None:
    import ast

    from agenttrace.runner import compare, compare_cli

    for module in (compare, compare_cli):
        assert module.__file__ is not None
        tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
        names = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
        assert not names & {"agenttrace.config", "agenttrace.llm.anthropic_client", "anthropic"}
