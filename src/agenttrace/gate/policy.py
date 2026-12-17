"""The conservative-v1 regression policy and the order in which the gate applies it.

Phases (each phase runs only if every earlier phase found no ERROR):

  1. Integrity   both directories exist, are digested, and pass `validate_run`.
                 -> ERROR INPUT_NOT_FOUND / ARTIFACT_INVALID
  2. Trust       pinned baseline digest; the baseline is approvable (completed, no errored trial,
                 no critical violation); the candidate's recorded config and git identities are the
                 expected ones; it is a different run and shares no trace or provider ids.
                 -> ERROR (one reason per failed check; all checks are reported)
  3. Comparability, WITHOUT the completeness requirement: same suite and cases, same trials per
                 case, same assertion ids, kinds and criticality per case, same judge instrument.
                 -> ERROR NOT_COMPARABLE / ASSERTION_DEFINITIONS_DIFFER / JUDGE_INSTRUMENT_DIFFERS
  4. Policy, on the recorded trials (complete or not). Every rule is evaluated; the decision is
     the most severe effect found:
       REGRESSION   CRITICAL_VIOLATION, DETERMINISTIC_FAILURES_INCREASED
                    (JUDGE_FAILURES_INCREASED too, under judge_failures=block)
       INCONCLUSIVE JUDGE_FAILURES_INCREASED (review), CANDIDATE_INCOMPLETE,
                    CANDIDATE_TRIALS_ERRORED, CANDIDATE_TRIALS_INCONCLUSIVE
       PASS         none of the above.
     So a critical violation or a deterministic failure increase is a REGRESSION even when the
     candidate is incomplete or has errored trials (a proven failure stays proven, as in
     `aggregate`); the incompleteness and errors are still listed as INCONCLUSIVE reasons.
     `compare_runs` is called only for a completed candidate (its own precondition), after
     phase 3, so an incomplete candidate is INCONCLUSIVE, never a comparison ERROR. Its labels
     are reported unchanged; a case it labels `observed_regression` can never end as PASS.

Classification of a trial (judge = `groundedness_judge` assertions, `agenttrace.evaluation.judge`):
  critical               a critical assertion FAILED (deterministic only: judges are never critical)
  deterministic failure  some FAILED assertion is not a judge assertion
  judge-only failure     FAILED assertions exist and all of them are judge assertions
  judge error            a judge assertion is ERROR (the trial is also `errored`)
  errored / inconclusive the trial outcome, from `trial_outcome`
"""

from collections.abc import Sequence
from pathlib import Path

from agenttrace.evaluation.judge import JUDGE_KIND
from agenttrace.evaluation.models import AssertionOutcome
from agenttrace.gate.evidence import Evidence, load_evidence
from agenttrace.gate.report import (
    CaseCounts,
    Effect,
    Expectations,
    GateCase,
    GateReport,
    Policy,
    ProvenanceCheck,
    Reason,
    Side,
    SideName,
    build_report,
    reason,
)
from agenttrace.persistence import ImportRejected
from agenttrace.runner.compare import ComparisonError, RunComparison, compare_runs
from agenttrace.runner.models import RunStatus, TrialOutcome, TrialResult


def _failed(trial: TrialResult, *, judge: bool) -> bool:
    ev = trial.evaluation
    return ev is not None and any(
        r.outcome is AssertionOutcome.FAILED and (r.kind == JUDGE_KIND) == judge for r in ev.results
    )


def case_counts(trials: Sequence[TrialResult], vacuous_passes: int | None = None) -> CaseCounts:
    deterministic = [_failed(t, judge=False) for t in trials]
    return CaseCounts(
        trials=len(trials),
        critical=sum(t.critical_violation for t in trials),
        deterministic_failures=sum(deterministic),
        judge_only_failures=sum(
            _failed(t, judge=True) and not d for t, d in zip(trials, deterministic, strict=True)
        ),
        judge_errors=sum(
            t.evaluation is not None
            and any(
                r.kind == JUDGE_KIND and r.outcome is AssertionOutcome.ERROR
                for r in t.evaluation.results
            )
            for t in trials
        ),
        errored=sum(t.outcome is TrialOutcome.ERRORED for t in trials),
        inconclusive=sum(t.outcome is TrialOutcome.INCONCLUSIVE for t in trials),
        vacuous_passes=vacuous_passes,
    )


def _side(e: Evidence) -> Side:
    r = e.run.result
    return Side(
        run_dir=e.run_dir.as_posix(),
        tree_sha256=e.tree_sha256,
        run_id=r.run_id,
        source=r.source,
        suite_id=r.suite_id,
        version=e.run.version.version,
        config_sha256=e.run.version.config_sha256,
        model=e.run.version.model,
        git_sha=e.run.git_sha,
        status=r.status,
        verdict=r.verdict,
        trials_per_case=r.trials_per_case,
        planned_trials=r.planned_trials,
        recorded_trials=r.recorded_trials,
        outcomes={o.value: n for o, n in r.counts.items()},
        critical_violations=r.critical_violations,
        judge=e.judge,
        cost=e.cost,
        files=e.files,
    )


# --- phase 2: trust ------------------------------------------------------------------------------


def _trust(
    b: Evidence, c: Evidence, expect: Expectations
) -> tuple[list[ProvenanceCheck], list[Reason]]:
    reasons: list[Reason] = []
    same_run = b.run.result.run_id == c.run.result.run_id
    checks = [
        (
            "baseline_tree_sha256",
            b.tree_sha256 == expect.baseline_tree_sha256,
            "BASELINE_DIGEST_MISMATCH",
            "baseline",
        ),
        (
            "candidate_config_sha256",
            c.run.version.config_sha256 == expect.candidate_config_sha256,
            "CANDIDATE_CONFIG_MISMATCH",
            "candidate",
        ),
        (
            "candidate_git_sha",
            c.run.git_sha == expect.candidate_git_sha,
            "CANDIDATE_GIT_MISMATCH",
            "candidate",
        ),
        ("distinct_run", not same_run, "SAME_RUN", None),
        (
            "no_shared_exchange_ids",
            same_run or not (b.exchange_ids & c.exchange_ids),
            "REUSED_EVIDENCE",
            "candidate",
        ),
    ]
    for _, passed, code, side in checks:
        if not passed:
            reasons.append(reason(code, "ERROR", side=side))

    base = b.run.result
    for problem, detail in (
        (base.status is not RunStatus.COMPLETED, "the baseline run is incomplete"),
        (base.counts[TrialOutcome.ERRORED] > 0, "the baseline has errored trials"),
        (base.critical_violations > 0, "the baseline has a critical violation"),
    ):
        if problem:
            reasons.append(
                reason("BASELINE_NOT_APPROVABLE", "ERROR", side="baseline", detail=detail)
            )
    for side, e in _pair(b, c):
        if any(
            r.kind == JUDGE_KIND and r.critical
            for t in e.run.result.trials
            if t.evaluation is not None
            for r in t.evaluation.results
        ):  # judge_assertion never does this: such a record was not produced by this tool
            reasons.append(
                reason(
                    "ARTIFACT_INVALID",
                    "ERROR",
                    side=side,
                    detail="a judge assertion is marked critical",
                )
            )
    return [ProvenanceCheck(check=name, passed=ok) for name, ok, _, _ in checks], reasons


# --- phase 3: comparability ----------------------------------------------------------------------


def _definitions(trials: Sequence[TrialResult]) -> dict[str, set[tuple[str, bool]]]:
    defs: dict[str, set[tuple[str, bool]]] = {}
    for t in trials:
        for r in t.evaluation.results if t.evaluation else ():
            defs.setdefault(r.assertion_id, set()).add((r.kind, r.critical))
    return defs


def _by_case(trials: Sequence[TrialResult], case_id: str) -> list[TrialResult]:
    return [t for t in trials if t.case_id == case_id]


def _comparability(b: Evidence, c: Evidence) -> list[Reason]:
    rb, rc = b.run.result, c.run.result
    if rb.suite_id != rc.suite_id or rb.case_ids != rc.case_ids:
        return [reason("NOT_COMPARABLE", "ERROR", detail="the runs used different suites or cases")]
    reasons: list[Reason] = []
    if rb.trials_per_case != rc.trials_per_case:
        reasons.append(
            reason(
                "NOT_COMPARABLE",
                "ERROR",
                detail="different trials per case; raw counts would not be comparable",
            )
        )
    for case_id in rb.case_ids:
        db, dc = (
            _definitions(_by_case(rb.trials, case_id)),
            _definitions(_by_case(rc.trials, case_id)),
        )
        if db and dc and db.keys() != dc.keys():  # as compare_runs: no ids, nothing to compare
            reasons.append(
                reason(
                    "NOT_COMPARABLE",
                    "ERROR",
                    case_id=case_id,
                    detail="the runs were judged by different assertions",
                )
            )
        elif any(len(v) > 1 for v in (*db.values(), *dc.values())) or (db and dc and db != dc):
            reasons.append(reason("ASSERTION_DEFINITIONS_DIFFER", "ERROR", case_id=case_id))
    jb, jc = b.judge, c.judge
    if (jb is None) != (jc is None) or (
        jb is not None
        and jc is not None
        and (
            jb.settings != jc.settings
            or len({(t.version, t.sha256) for t in (*jb.templates, *jc.templates)}) > 1
        )
    ):
        reasons.append(reason("JUDGE_INSTRUMENT_DIFFERS", "ERROR"))
    return reasons


# --- phase 4: policy -----------------------------------------------------------------------------


def _vacuous(comparison: RunComparison | None, case_id: str) -> tuple[int | None, int | None]:
    if comparison is None:
        return None, None
    case = next(x for x in comparison.cases if x.case_id == case_id)
    return sum(d.vacuous_a for d in case.assertions), sum(d.vacuous_b for d in case.assertions)


def _policy(
    b: Evidence, c: Evidence, policy: Policy
) -> tuple[tuple[GateCase, ...], RunComparison | None, list[Reason]]:
    rb, rc = b.run.result, c.run.result
    reasons: list[Reason] = []
    comparison: RunComparison | None = None
    if rc.status is RunStatus.COMPLETED:  # compare_runs' remaining precondition
        try:
            comparison = compare_runs(
                rb, rc, label_a="baseline", label_b="candidate", cost_a=b.cost, cost_b=c.cost
            )
        except ComparisonError as exc:  # unreachable after phase 3; never treated as a pass
            return (), None, [reason("NOT_COMPARABLE", "ERROR", detail=str(exc))]
    else:
        reasons.append(reason("CANDIDATE_INCOMPLETE", "INCONCLUSIVE", side="candidate"))

    judge_effect: Effect = "REGRESSION" if policy.judge_failures == "block" else "INCONCLUSIVE"
    labels = {x.case_id: x.label for x in comparison.cases} if comparison else {}
    cases: list[GateCase] = []
    for case_id in rb.case_ids:
        vac_b, vac_c = _vacuous(comparison, case_id)
        base = case_counts(_by_case(rb.trials, case_id), vac_b)
        cand = case_counts(_by_case(rc.trials, case_id), vac_c)
        cases.append(
            GateCase(
                case_id=case_id, comparison_label=labels.get(case_id), baseline=base, candidate=cand
            )
        )

        def add(code: str, effect: Effect, side: SideName = "candidate") -> None:
            reasons.append(reason(code, effect, side=side, case_id=case_id))  # noqa: B023

        if cand.critical:
            add("CRITICAL_VIOLATION", "REGRESSION")
        if cand.deterministic_failures > base.deterministic_failures:
            add("DETERMINISTIC_FAILURES_INCREASED", "REGRESSION")
        if cand.judge_only_failures > base.judge_only_failures:
            add("JUDGE_FAILURES_INCREASED", judge_effect)
        if cand.errored:
            add("CANDIDATE_TRIALS_ERRORED", "INCONCLUSIVE")
        if cand.inconclusive:
            add("CANDIDATE_TRIALS_INCONCLUSIVE", "INCONCLUSIVE")
        if base.deterministic_failures or base.judge_only_failures:
            add("BASELINE_KNOWN_FAILURES", "WARNING", "baseline")
        if base.inconclusive:
            add("BASELINE_INCONCLUSIVE_TRIALS", "WARNING", "baseline")
        if (cand.deterministic_failures or cand.judge_only_failures) and (
            cand.deterministic_failures <= base.deterministic_failures
            and cand.judge_only_failures <= base.judge_only_failures
        ):
            add("CANDIDATE_KNOWN_FAILURES", "WARNING")
        if labels.get(case_id) == "observed_fix":
            add("OBSERVED_FIX", "WARNING")
        if vac_b is not None and vac_c is not None and vac_c > vac_b:
            add("VACUOUS_PASSES_INCREASED", "WARNING")

    for side, e in _pair(b, c):
        if not e.cost.complete:
            reasons.append(reason("COST_INCOMPLETE", "WARNING", side=side))

    # Safety net: an observed regression is never passed silently, whatever the rules above say.
    if (
        comparison is not None
        and comparison.regression_observed
        and not any(r.effect in ("REGRESSION", "INCONCLUSIVE") for r in reasons)
    ):
        reasons.append(reason("OBSERVED_REGRESSION_UNCLASSIFIED", "INCONCLUSIVE"))
    return tuple(cases), comparison, reasons


# --- the gate ------------------------------------------------------------------------------------


def _pair(b: Evidence, c: Evidence) -> tuple[tuple[SideName, Evidence], ...]:
    return (("baseline", b), ("candidate", c))


def run_gate(
    *, baseline_dir: Path, candidate_dir: Path, expectations: Expectations, policy: Policy
) -> GateReport:
    """Apply the phases in order. Offline: reads the two directories, nothing else."""
    reasons: list[Reason] = []
    loaded: dict[SideName, Evidence] = {}
    paths: tuple[tuple[SideName, Path], ...] = (
        ("baseline", Path(baseline_dir)),
        ("candidate", Path(candidate_dir)),
    )
    for side, path in paths:
        if not path.is_dir():
            reasons.append(reason("INPUT_NOT_FOUND", "ERROR", side=side))
            continue
        try:
            loaded[side] = load_evidence(path)
        except ImportRejected as exc:  # fixed text plus file names; never evidence values
            reasons.append(reason("ARTIFACT_INVALID", "ERROR", side=side, detail=str(exc)))

    def report(
        found: list[Reason],
        checks: list[ProvenanceCheck] | None = None,
        cases: tuple[GateCase, ...] = (),
        comparison: RunComparison | None = None,
    ) -> GateReport:
        b, c = loaded.get("baseline"), loaded.get("candidate")
        return build_report(
            policy=policy,
            expectations=expectations,
            reasons=found,
            checks=checks,
            baseline=_side(b) if b else None,
            candidate=_side(c) if c else None,
            cases=cases,
            comparison=comparison,
        )

    if reasons:
        return report(reasons)
    b, c = loaded["baseline"], loaded["candidate"]
    checks, reasons = _trust(b, c, expectations)
    if reasons:
        return report(reasons, checks)
    reasons = _comparability(b, c)
    if reasons:
        return report(reasons, checks)
    cases, comparison, reasons = _policy(b, c, policy)
    return report(reasons, checks, cases, comparison)
