"""M5.2: the offline CI regression gate. Synthetic run directories only (tmp_path); see
`gate_fixtures`. No network (conftest guard), no database, no API key, no provider call."""

import ast
import json
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from gate_fixtures import (
    BASE_CONFIG,
    BASE_RUN,
    CAND_RUN,
    OTHER_TEMPLATE,
    RunSpec,
    base_spec,
    build,
    cand_spec,
)
from persistence_fixtures import GIT_SHA, edit_json, fingerprint
from pydantic import ValidationError

from agenttrace.gate import cli, policy
from agenttrace.gate.evidence import tree_digest
from agenttrace.gate.report import (
    EXIT_CODES,
    REASONS,
    Decision,
    Expectations,
    GateReport,
    Policy,
    build_report,
    format_summary,
    reason,
    to_json,
)
from agenttrace.runner.compare import load_run

Prepare = Callable[[Path, Path], None]


def _dirs(tmp_path: Path, base: RunSpec, cand: RunSpec) -> tuple[Path, Path]:
    return build(tmp_path / "b", base), build(tmp_path / "c", cand)


def _expect(b: Path, cand: RunSpec, override: dict[str, str] | None = None) -> Expectations:
    values = {
        "baseline_tree_sha256": tree_digest(b)[0],
        "candidate_config_sha256": cand.config_sha256,
        "candidate_git_sha": cand.git_sha,
    }
    return Expectations(**(values | (override or {})))


def gate(
    tmp_path: Path,
    base: RunSpec | None = None,
    cand: RunSpec | None = None,
    *,
    judge: str = "review",
    prepare: Prepare | None = None,
    expect: dict[str, str] | None = None,
) -> GateReport:
    base, cand = base or base_spec(), cand or cand_spec()
    b, c = _dirs(tmp_path, base, cand)
    expectations = _expect(b, cand, expect)  # pinned at "approval", before any change below
    if prepare is not None:
        prepare(b, c)
    return policy.run_gate(
        baseline_dir=b,
        candidate_dir=c,
        expectations=expectations,
        policy=Policy(judge_failures=judge),  # type: ignore[arg-type]
    )


def blocking(report: GateReport) -> set[str]:
    return {r.code for r in report.reasons if r.effect != "WARNING"}


def warnings(report: GateReport) -> set[tuple[str, str | None, str | None]]:
    return {(r.code, r.side, r.case_id) for r in report.reasons if r.effect == "WARNING"}


def case(report: GateReport, case_id: str):  # type: ignore[no-untyped-def]
    return next(c for c in report.cases if c.case_id == case_id)


# --- decisions per candidate behaviour (one trial changed, baseline all passing) -----------------

BEHAVIOURS = [
    ("pass", Decision.PASS, set()),
    ("vacuous", Decision.PASS, set()),
    ("det_fail", Decision.REGRESSION, {"DETERMINISTIC_FAILURES_INCREASED"}),
    ("critical", Decision.REGRESSION, {"CRITICAL_VIOLATION", "DETERMINISTIC_FAILURES_INCREASED"}),
    ("det_judge_fail", Decision.REGRESSION, {"DETERMINISTIC_FAILURES_INCREASED"}),
    ("judge_fail", Decision.INCONCLUSIVE, {"JUDGE_FAILURES_INCREASED"}),
    ("judge_error", Decision.INCONCLUSIVE, {"CANDIDATE_TRIALS_ERRORED"}),
    ("inconclusive", Decision.INCONCLUSIVE, {"CANDIDATE_TRIALS_INCONCLUSIVE"}),
    ("errored", Decision.INCONCLUSIVE, {"CANDIDATE_TRIALS_ERRORED"}),
    ("setup_error", Decision.INCONCLUSIVE, {"CANDIDATE_TRIALS_ERRORED"}),
    (
        "critical_errored",
        Decision.REGRESSION,
        {"CRITICAL_VIOLATION", "DETERMINISTIC_FAILURES_INCREASED", "CANDIDATE_TRIALS_ERRORED"},
    ),
]


@pytest.mark.parametrize(("behaviour", "decision", "codes"), BEHAVIOURS)
def test_each_candidate_behaviour_has_one_decision(
    tmp_path: Path, behaviour: str, decision: Decision, codes: set[str]
) -> None:
    report = gate(
        tmp_path, base_spec(rag=True), cand_spec(rag=True, behaviour={"case-a--t0": behaviour})
    )
    assert report.decision is decision
    assert report.exit_code == EXIT_CODES[decision]
    assert blocking(report) == codes
    assert all(r.case_id == "case-a" for r in report.reasons if r.effect != "WARNING")
    assert report.comparison is not None  # every candidate here is complete
    if report.comparison.regression_observed:  # the engine's label never ends as PASS
        assert report.decision is not Decision.PASS
    assert all(c.passed for c in report.provenance_checks)


def test_identical_behaviour_passes_with_both_identities_and_the_caveat(tmp_path: Path) -> None:
    report = gate(tmp_path)
    assert report.decision is Decision.PASS and report.exit_code == 0
    assert report.reasons == ()
    assert [c.comparison_label for c in report.cases] == ["unchanged", "unchanged"]
    assert report.baseline is not None and report.candidate is not None
    assert (report.baseline.run_id, report.candidate.run_id) == (BASE_RUN, CAND_RUN)
    assert report.candidate.config_sha256 == "bb" * 32
    assert report.policy.model_dump() == {
        "name": "conservative-v1",
        "judge_failures": "review",
        "inconclusive": "strict",
        "cost": "reported_not_gated",
    }
    assert "not proof" in report.caveat
    assert any("does not authenticate provider responses" in x for x in report.limitations)


def test_judge_only_failures_need_review_or_block_but_never_pass(tmp_path: Path) -> None:
    base, cand = base_spec(rag=True), cand_spec(rag=True, behaviour={"case-a--t0": "judge_fail"})
    review = gate(tmp_path / "review", base, cand)
    block = gate(tmp_path / "block", base, cand, judge="block")
    assert review.comparison is not None
    assert case(review, "case-a").comparison_label == "observed_regression"  # the engine's label
    assert review.decision is Decision.INCONCLUSIVE  # ... yet not a deterministic regression
    assert block.decision is Decision.REGRESSION
    assert {r.effect for r in block.reasons if r.code == "JUDGE_FAILURES_INCREASED"} == {
        "REGRESSION"
    }
    counts = case(review, "case-a").candidate
    assert (counts.deterministic_failures, counts.judge_only_failures, counts.critical) == (0, 1, 0)


def test_a_trial_failing_a_deterministic_check_and_the_judge_counts_as_deterministic(
    tmp_path: Path,
) -> None:
    report = gate(
        tmp_path,
        base_spec(rag=True),
        cand_spec(rag=True, behaviour={"case-a--t0": "det_judge_fail"}),
    )
    counts = case(report, "case-a").candidate
    assert (counts.deterministic_failures, counts.judge_only_failures) == (1, 0)
    assert "JUDGE_FAILURES_INCREASED" not in blocking(report)


def test_a_judge_infrastructure_error_is_inconclusive_never_a_failure(tmp_path: Path) -> None:
    report = gate(
        tmp_path, base_spec(rag=True), cand_spec(rag=True, behaviour={"case-a--t0": "judge_error"})
    )
    counts = case(report, "case-a").candidate
    assert (counts.judge_errors, counts.errored, counts.judge_only_failures) == (1, 1, 0)
    assert (counts.deterministic_failures, counts.critical) == (0, 0)
    assert report.decision is Decision.INCONCLUSIVE
    assert ("COST_INCOMPLETE", "candidate", None) in warnings(report)  # the failed judge call


# --- precedence ----------------------------------------------------------------------------------


def test_an_incomplete_candidate_is_inconclusive_not_a_comparison_error(tmp_path: Path) -> None:
    report = gate(tmp_path, cand=cand_spec(missing=("case-b--t1",)))
    assert report.decision is Decision.INCONCLUSIVE
    assert blocking(report) == {"CANDIDATE_INCOMPLETE"}
    assert report.comparison is None  # compare_runs refuses incomplete runs: never called
    assert [c.comparison_label for c in report.cases] == [None, None]
    assert case(report, "case-b").candidate.trials == 1


def test_a_critical_violation_wins_over_incomplete_execution_and_errors(tmp_path: Path) -> None:
    cand = cand_spec(behaviour={"case-a--t0": "critical_errored"}, missing=("case-b--t1",))
    report = gate(tmp_path, cand=cand)
    assert report.decision is Decision.REGRESSION
    assert blocking(report) == {
        "CRITICAL_VIOLATION",
        "DETERMINISTIC_FAILURES_INCREASED",
        "CANDIDATE_TRIALS_ERRORED",
        "CANDIDATE_INCOMPLETE",
    }
    assert [r.effect for r in report.reasons][:2] == ["REGRESSION", "REGRESSION"]  # sorted
    assert report.comparison is None


def test_trust_and_comparability_errors_come_before_any_regression(tmp_path: Path) -> None:
    critical = {"case-a--t0": "critical"}
    untrusted = gate(
        tmp_path / "t", cand=cand_spec(behaviour=critical), expect={"candidate_git_sha": "12" * 20}
    )
    assert untrusted.decision is Decision.ERROR and untrusted.exit_code == 3
    assert blocking(untrusted) == {"CANDIDATE_GIT_MISMATCH"}
    assert untrusted.cases == () and untrusted.comparison is None
    other_suite = gate(tmp_path / "s", cand=cand_spec(behaviour=critical, suite_id="other-suite"))
    assert other_suite.decision is Decision.ERROR
    assert blocking(other_suite) == {"NOT_COMPARABLE"}


# --- baselines, inconclusive, vacuous ------------------------------------------------------------


def test_known_baseline_failures_are_reported_and_only_an_increase_blocks(tmp_path: Path) -> None:
    known = {"case-a--t0": "det_fail"}
    same = gate(tmp_path / "same", base_spec(behaviour=known), cand_spec(behaviour=known))
    assert same.decision is Decision.PASS
    assert warnings(same) == {
        ("BASELINE_KNOWN_FAILURES", "baseline", "case-a"),
        ("CANDIDATE_KNOWN_FAILURES", "candidate", "case-a"),
    }
    fixed = gate(tmp_path / "fixed", base_spec(behaviour=known), cand_spec())
    assert fixed.decision is Decision.PASS
    assert ("OBSERVED_FIX", "candidate", "case-a") in warnings(fixed)
    worse = gate(
        tmp_path / "worse",
        base_spec(behaviour=known),
        cand_spec(behaviour={"case-a--t0": "det_fail", "case-a--t1": "det_fail"}),
    )
    assert worse.decision is Decision.REGRESSION
    judged = {"case-a--t0": "judge_fail"}
    judge_known = gate(
        tmp_path / "judge",
        base_spec(rag=True, behaviour=judged),
        cand_spec(rag=True, behaviour=judged),
    )
    assert judge_known.decision is Decision.PASS


@pytest.mark.parametrize(
    ("base", "detail"),
    [
        (base_spec(behaviour={"case-a--t0": "critical"}), "the baseline has a critical violation"),
        (base_spec(behaviour={"case-a--t0": "errored"}), "the baseline has errored trials"),
        (base_spec(missing=("case-a--t1",)), "the baseline run is incomplete"),
    ],
)
def test_a_baseline_that_cannot_be_approved_is_an_error(
    tmp_path: Path, base: RunSpec, detail: str
) -> None:
    report = gate(tmp_path, base)
    assert report.decision is Decision.ERROR
    assert [(r.code, r.detail) for r in report.reasons] == [("BASELINE_NOT_APPROVABLE", detail)]


def test_inconclusive_handling_is_strict_even_when_the_baseline_was_inconclusive(
    tmp_path: Path,
) -> None:
    unclear = {"case-a--t0": "inconclusive"}
    report = gate(tmp_path, base_spec(behaviour=unclear), cand_spec(behaviour=unclear))
    assert report.decision is Decision.INCONCLUSIVE
    assert blocking(report) == {"CANDIDATE_TRIALS_INCONCLUSIVE"}
    assert ("BASELINE_INCONCLUSIVE_TRIALS", "baseline", "case-a") in warnings(report)


def test_more_vacuous_passes_are_a_warning_and_counted(tmp_path: Path) -> None:
    report = gate(tmp_path, cand=cand_spec(behaviour={"case-a--t0": "vacuous"}))
    assert report.decision is Decision.PASS
    assert warnings(report) == {("VACUOUS_PASSES_INCREASED", "candidate", "case-a")}
    counts = case(report, "case-a")
    assert (counts.baseline.vacuous_passes, counts.candidate.vacuous_passes) == (0, 1)


# --- invalid evidence ----------------------------------------------------------------------------


def _result_file(run_dir: Path) -> Path:
    return next(run_dir.glob("provider_run-*.json"))


def _set_verdict_pass(b: Path, c: Path) -> None:
    edit_json(_result_file(c), lambda d: d.update(verdict="PASS"))


def _break_json(b: Path, c: Path) -> None:
    (c / "trials" / "case-a--t0.json").write_text("{not json", encoding="utf-8")


def _drop_result(b: Path, c: Path) -> None:
    _result_file(c).unlink()


def _interrupted(b: Path, c: Path) -> None:
    shutil.copy(c / "trials" / "case-a--t1.json", c / "trials" / "case-a--t1.interrupted.json")


def _scripted(b: Path, c: Path) -> None:
    edit_json(c / "manifest.json", lambda d: d.update(source="scripted_run"))


def _edit_cost(b: Path, c: Path) -> None:
    edit_json(c / "cost.json", lambda d: d["calls"][0]["cost"].update(usd="0.5"))


def _edit_record_evaluation(b: Path, c: Path) -> None:
    edit_json(
        c / "trials" / "case-a--t0.json",
        lambda d: d["evaluation"]["results"][0].update(outcome="passed", explanation="edited"),
    )


def _corrupt_baseline(b: Path, c: Path) -> None:
    edit_json(_result_file(b), lambda d: d.update(recorded_trials=99))


@pytest.mark.parametrize(
    ("prepare", "side", "detail"),
    [
        (_set_verdict_pass, "candidate", "invalid run result"),
        (_break_json, "candidate", "not valid JSON: trials/case-a--t0.json"),
        (_drop_result, "candidate", "missing required file: the run result"),
        (_interrupted, "candidate", "partial trial record present"),
        (_scripted, "candidate", "source is not stored"),
        (_edit_cost, "candidate", "cost records differ"),
        (_edit_record_evaluation, "candidate", "evaluation differs from the run result"),
        (_corrupt_baseline, "baseline", "invalid run result"),
    ],
)
def test_invalid_or_tampered_evidence_is_an_error(
    tmp_path: Path, prepare: Prepare, side: str, detail: str
) -> None:
    report = gate(tmp_path, cand=cand_spec(behaviour={"case-a--t0": "det_fail"}), prepare=prepare)
    assert report.decision is Decision.ERROR and report.exit_code == 3
    assert blocking(report) >= {"ARTIFACT_INVALID"}
    invalid = [r for r in report.reasons if r.code == "ARTIFACT_INVALID"]
    assert [r.side for r in invalid] == [side]
    assert detail in invalid[0].detail
    assert report.cases == () and report.comparison is None


def test_missing_directories_are_errors(tmp_path: Path) -> None:
    report = policy.run_gate(
        baseline_dir=tmp_path / "nope-b",
        candidate_dir=tmp_path / "nope-c",
        expectations=Expectations(
            baseline_tree_sha256="0" * 64,
            candidate_config_sha256="0" * 64,
            candidate_git_sha="0" * 40,
        ),
        policy=Policy(judge_failures="review"),
    )
    assert report.decision is Decision.ERROR
    assert [(r.code, r.side) for r in report.reasons] == [
        ("INPUT_NOT_FOUND", "baseline"),
        ("INPUT_NOT_FOUND", "candidate"),
    ]
    assert report.baseline is None and report.candidate is None


def test_a_judge_assertion_marked_critical_is_refused(tmp_path: Path) -> None:
    def forge(b: Path, c: Path) -> None:  # consistent everywhere, so validate_run accepts it
        def critical_judge(evaluation: dict) -> None:  # type: ignore[type-arg]
            evaluation["results"][-1]["critical"] = True
            evaluation["critical_violation"] = True

        def result(d: dict) -> None:  # type: ignore[type-arg]
            critical_judge(d["trials"][0]["evaluation"])
            d["trials"][0]["critical_violation"] = True
            d["critical_violations"] = 1

        edit_json(_result_file(c), result)
        edit_json(c / "trials" / "case-a--t0.json", lambda d: critical_judge(d["evaluation"]))

    cand = cand_spec(rag=True, behaviour={"case-a--t0": "judge_fail"})
    report = gate(tmp_path, base_spec(rag=True), cand, prepare=forge)
    assert [(r.code, r.side, r.detail) for r in report.reasons] == [
        ("ARTIFACT_INVALID", "candidate", "a judge assertion is marked critical")
    ]


# --- trust: digest, identities, reuse ------------------------------------------------------------


def test_the_baseline_digest_pins_every_byte_and_file(tmp_path: Path) -> None:
    def edit_free_text(b: Path, c: Path) -> None:  # still valid evidence, but not the approved one
        edit_json(b / "trials" / "case-a--t0.json", lambda d: d.update(evidence={"note": "x"}))

    def add_file(b: Path, c: Path) -> None:
        (b / "notes.txt").write_text("synthetic", encoding="utf-8")

    for name, prepare in (("edit", edit_free_text), ("add", add_file)):
        report = gate(tmp_path / name, prepare=prepare)
        assert [(r.code, r.side) for r in report.reasons] == [
            ("BASELINE_DIGEST_MISMATCH", "baseline")
        ]
        checks = {c.check: c.passed for c in report.provenance_checks}
        assert checks["baseline_tree_sha256"] is False
    wrong = gate(tmp_path / "wrong", expect={"baseline_tree_sha256": "0" * 64})
    assert blocking(wrong) == {"BASELINE_DIGEST_MISMATCH"}


def test_tree_digest_is_stable_and_path_sensitive(tmp_path: Path) -> None:
    run = build(tmp_path, base_spec())
    first, files = tree_digest(run)
    assert tree_digest(run)[0] == first and len(first) == 64
    assert [f.path for f in files] == sorted(f.path for f in files)
    assert "trials/case-a--t0.json" in {f.path for f in files}
    # same sort position, so only the path itself differs in the digest input
    (run / "trials" / "case-a--t0.json").rename(run / "trials" / "case-a--t0x.json")
    assert tree_digest(run)[0] != first


@pytest.mark.parametrize(
    ("override", "code"),
    [
        ({"candidate_config_sha256": BASE_CONFIG}, "CANDIDATE_CONFIG_MISMATCH"),
        ({"candidate_git_sha": "12" * 20}, "CANDIDATE_GIT_MISMATCH"),
    ],
)
def test_the_candidate_must_have_the_expected_recorded_identity(
    tmp_path: Path, override: dict[str, str], code: str
) -> None:
    report = gate(tmp_path, expect=override)
    assert report.decision is Decision.ERROR
    assert blocking(report) == {code}


def test_stale_candidate_evidence_from_another_commit_is_refused(tmp_path: Path) -> None:
    stale = cand_spec(git_sha=GIT_SHA)  # evaluated at the baseline's commit, not the change
    b, c = _dirs(tmp_path, base_spec(), stale)
    report = policy.run_gate(
        baseline_dir=b,
        candidate_dir=c,
        expectations=_expect(b, stale, {"candidate_git_sha": "ef" * 20}),  # the commit under test
        policy=Policy(judge_failures="review"),
    )
    assert blocking(report) == {"CANDIDATE_GIT_MISMATCH"}


def test_the_same_run_and_reused_evidence_are_refused(tmp_path: Path) -> None:
    b = build(tmp_path / "b", base_spec())
    same = policy.run_gate(
        baseline_dir=b,
        candidate_dir=b,
        expectations=_expect(b, base_spec()),
        policy=Policy(judge_failures="review"),
    )
    assert [r.code for r in same.reasons] == ["SAME_RUN"]  # not also REUSED_EVIDENCE
    reused = gate(tmp_path / "r", cand=cand_spec(id_seed=BASE_RUN))  # new run id, old exchanges
    assert [(r.code, r.side) for r in reused.reasons] == [("REUSED_EVIDENCE", "candidate")]


# --- comparability -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cand", "expected"),
    [
        (cand_spec(suite_id="other-suite"), {"NOT_COMPARABLE"}),
        (cand_spec(cases=("case-a",)), {"NOT_COMPARABLE"}),
        (cand_spec(trials=3), {"NOT_COMPARABLE"}),
        (cand_spec(critical_flag_on="status"), {"ASSERTION_DEFINITIONS_DIFFER"}),
        (cand_spec(rag=True), {"NOT_COMPARABLE", "JUDGE_INSTRUMENT_DIFFERS"}),
    ],
)
def test_incompatible_runs_are_errors(tmp_path: Path, cand: RunSpec, expected: set[str]) -> None:
    report = gate(tmp_path, cand=cand)
    assert report.decision is Decision.ERROR
    assert blocking(report) == expected


@pytest.mark.parametrize(
    "cand",
    [
        cand_spec(rag=True, template=OTHER_TEMPLATE),
        cand_spec(rag=True, judge_plan={"judge_max_claims": 4}),
    ],
)
def test_a_different_judge_instrument_is_not_comparable(tmp_path: Path, cand: RunSpec) -> None:
    report = gate(tmp_path, base_spec(rag=True), cand)
    assert report.decision is Decision.ERROR
    assert [r.code for r in report.reasons] == ["JUDGE_INSTRUMENT_DIFFERS"]


# --- costs ---------------------------------------------------------------------------------------


def test_costs_match_the_comparison_engine_exactly_and_are_never_gated(tmp_path: Path) -> None:
    exact = gate(tmp_path / "exact")
    assert exact.candidate is not None
    assert exact.candidate.cost.model_dump() == {
        "known_usd": "0.0000600",
        "upper_bound_usd": "0.0000600",
        "complete": True,
        "parts": ("agent",),
    }
    unknown = gate(tmp_path / "unknown", cand=cand_spec(unpriced=("case-a--t0",)))
    assert unknown.decision is Decision.PASS
    assert unknown.candidate is not None and unknown.candidate.cost.complete is False
    assert unknown.candidate.cost.known_usd == "0.0000450"  # the priced part only, not rounded
    assert warnings(unknown) == {("COST_INCOMPLETE", "candidate", None)}
    rag = gate(tmp_path / "rag", base_spec(rag=True), cand_spec(rag=True))
    assert rag.candidate is not None
    assert rag.candidate.cost.parts == ("agent", "judge", "embeddings")
    assert rag.candidate.cost.complete is False  # embeddings are an upper bound
    for report, root in ((unknown, "unknown"), (rag, "rag")):
        assert report.candidate is not None
        engine = load_run(_result_file(tmp_path / root / "c" / CAND_RUN))[1]
        assert report.candidate.cost == engine
    text = format_summary(unknown)
    assert "cost >= $0.0000450, <= $" in text and "(incomplete)" in text


# --- report and CLI ------------------------------------------------------------------------------


def _cli_args(b: Path, c: Path, cand: RunSpec, *extra: str) -> list[str]:
    return [
        "check",
        "--baseline", str(b),
        "--baseline-sha256", tree_digest(b)[0],
        "--candidate", str(c),
        "--expect-config-sha256", cand.config_sha256,
        "--expect-git-sha", cand.git_sha,
        *extra,
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("behaviour", "digest_ok", "code"),
    [("pass", True, 0), ("det_fail", True, 1), ("inconclusive", True, 2), ("pass", False, 3)],
)
def test_cli_exit_codes_and_the_json_report_agree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], behaviour: str, digest_ok: bool, code: int
) -> None:
    cand = cand_spec(behaviour={"case-a--t0": behaviour})
    b, c = _dirs(tmp_path, base_spec(), cand)
    args = _cli_args(b, c, cand, "--report-json", str(tmp_path / "report.json"))
    if not digest_ok:
        args[args.index("--baseline-sha256") + 1] = "0" * 64
    assert cli.main(args) == code
    report = GateReport.model_validate_json((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert report.exit_code == code and EXIT_CODES[report.decision] == code
    out = capsys.readouterr().out
    assert out.startswith(f"AGENTTRACE GATE: {report.decision.value} (exit {code})")
    assert out.isascii() and "does not authenticate provider responses" in out


def test_report_bytes_are_deterministic(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cand = cand_spec(rag=True, behaviour={"case-a--t0": "judge_fail", "case-b--t1": "vacuous"})
    b, c = _dirs(tmp_path, base_spec(rag=True), cand)
    for name in ("one.json", "two.json"):
        assert cli.main(_cli_args(b, c, cand, "--report-json", str(tmp_path / name))) == 2
    one = (tmp_path / "one.json").read_bytes()
    assert one == (tmp_path / "two.json").read_bytes()
    assert one.endswith(b"\n") and b"\r" not in one
    payload = json.loads(one)
    assert list(payload)[:3] == ["report_version", "decision", "exit_code"]
    assert payload["comparison"]["cases"][0]["label"] == "observed_regression"
    assert one.decode("utf-8") == to_json(GateReport.model_validate(payload))
    capsys.readouterr()


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["check"],
        ["frobnicate"],
        ["check", "--baseline", "b", "--baseline-sha256", "XYZ", "--candidate", "c",
         "--expect-config-sha256", "0" * 64, "--expect-git-sha", "0" * 40],
        ["check", "--baseline", "b", "--baseline-sha256", "A" * 64, "--candidate", "c",
         "--expect-config-sha256", "0" * 64, "--expect-git-sha", "0" * 40],
        ["check", "--baseline", "b", "--baseline-sha256", "0" * 64, "--candidate", "c",
         "--expect-config-sha256", "0" * 64, "--expect-git-sha", "0" * 40,
         "--judge-failures", "advisory"],
    ],
)  # fmt: skip
def test_usage_errors_exit_3(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(argv) == 3
    assert "USAGE_ERROR" in capsys.readouterr().err


def test_help_exits_0(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--help"]) == 0
    capsys.readouterr()


def test_an_unwritable_report_turns_any_decision_into_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cand = cand_spec()
    b, c = _dirs(tmp_path, base_spec(), cand)
    existing = tmp_path / "existing.json"
    existing.write_text("keep", encoding="utf-8")
    assert cli.main(_cli_args(b, c, cand, "--report-json", str(existing))) == 3
    assert existing.read_text(encoding="utf-8") == "keep"
    assert "REPORT_WRITE_FAILED" in capsys.readouterr().out
    assert cli.main(_cli_args(b, c, cand, "--report-json", str(tmp_path / "no" / "r.json"))) == 3
    capsys.readouterr()


def test_digest_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run = build(tmp_path, base_spec())
    assert cli.main(["digest", str(run)]) == 0
    assert capsys.readouterr().out.strip() == tree_digest(run)[0]
    assert cli.main(["digest", str(tmp_path / "missing")]) == 3
    assert "INPUT_NOT_FOUND" in capsys.readouterr().err


def test_an_unexpected_gate_failure_fails_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    cand = cand_spec()
    b, c = _dirs(tmp_path, base_spec(), cand)

    def boom(**_: object) -> GateReport:
        raise RuntimeError("secret detail that must not be printed")

    monkeypatch.setattr(cli, "run_gate", boom)
    assert cli.main(_cli_args(b, c, cand)) == 3
    out = capsys.readouterr().out
    assert "INTERNAL_ERROR" in out and "unexpected RuntimeError" in out and "secret" not in out


def test_an_unclassified_observed_regression_is_never_passed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(policy, "_failed", lambda trial, judge: False)  # a classification bug
    report = gate(tmp_path, cand=cand_spec(behaviour={"case-a--t0": "det_fail"}))
    assert report.comparison is not None and report.comparison.regression_observed
    assert report.decision is Decision.INCONCLUSIVE
    assert blocking(report) == {"OBSERVED_REGRESSION_UNCLASSIFIED"}


def test_the_report_cannot_contradict_its_reasons(tmp_path: Path) -> None:
    passing = gate(tmp_path)
    data = passing.model_dump()
    with pytest.raises(ValidationError):  # PASS with a blocking reason
        GateReport.model_validate(
            data | {"reasons": [reason("CANDIDATE_INCOMPLETE", "INCONCLUSIVE").model_dump()]}
        )
    with pytest.raises(ValidationError):  # wrong exit code
        GateReport.model_validate(data | {"exit_code": 1})
    with pytest.raises(ValidationError):  # PASS without a comparison
        GateReport.model_validate(data | {"comparison": None})
    with pytest.raises(ValidationError):  # unknown reason code
        reason("MADE_UP", "WARNING")
    with pytest.raises(ValidationError):  # no reasons but no evidence either: never a PASS
        build_report(policy=passing.policy, expectations=passing.expectations, reasons=[])


def test_every_reason_code_is_reachable_or_cli_level() -> None:
    cli_level = {"REPORT_WRITE_FAILED", "INTERNAL_ERROR"}
    source = Path(policy.__file__).read_text(encoding="utf-8")
    for code in set(REASONS) - cli_level:
        assert f'"{code}"' in source, code


def test_the_gate_is_offline_and_never_touches_the_source_evidence(tmp_path: Path) -> None:
    from agenttrace.gate import evidence, report

    forbidden = {
        "agenttrace.config",
        "agenttrace.llm.anthropic_client",
        "agenttrace.db.engine",
        "agenttrace.db.config",
        "anthropic",
        "httpx",
        "socket",
        "urllib",
    }
    for module in (cli, evidence, policy, report):
        assert module.__file__ is not None
        tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
        names = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
        names |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        assert not names & forbidden, module.__name__
    cand = cand_spec(rag=True, behaviour={"case-a--t0": "judge_fail"})
    b, c = _dirs(tmp_path, base_spec(rag=True), cand)
    before = fingerprint(b), fingerprint(c)
    policy.run_gate(
        baseline_dir=b,
        candidate_dir=c,
        expectations=_expect(b, cand),
        policy=Policy(judge_failures="review"),
    )
    assert (fingerprint(b), fingerprint(c)) == before
