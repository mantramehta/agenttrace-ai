"""Compare two saved runs and report what was OBSERVED, never what was proven.

Rules (docs/architecture.md section 3.7):
* Only honestly comparable runs are compared. Both must be completed, from the same `source`
  (provider evidence is never mixed with scripted results), the same suite and cases, and judged
  by the same assertions (compared by id, from the stored evaluations). Anything else raises
  `ComparisonError` with a fixed message.
* Output is counts, not percentages or statistics. LLM output varies between runs and a few trials
  cannot establish reliability, so a difference is "observed", and the caveat is always printed.
* An assertion result whose `actual` is `{"vacuous": true, ...}` passed only because the agent said
  nothing checkable. It is counted separately so silence is never read as accuracy.
* Cost comes from a saved cost record when one exists (live runs); otherwise "no cost evidence".
  RAG runs (M2.7) also save `judge_cost.json` and `embedding_cost.json`; when present they are
  added in. Embedding spend is only an upper bound, so such a total is never shown as exact.
* A groundedness-judge result covers only the claims the judge selected; when one is compared,
  its stored coverage note is printed with the comparison.
"""

import json
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from agenttrace.llm.metering import CostSummary
from agenttrace.runner.models import RunResult, RunStatus, TrialOutcome, TrialResult, Verdict
from agenttrace.runner.storage import read_run_result

CAVEAT = (
    "Observed counts only. LLM output varies between runs and a few trials cannot establish "
    "reliability: a difference here is not proof of an improvement or a regression."
)
Label = Literal["observed_regression", "observed_fix", "changed", "unchanged"]


class ComparisonError(ValueError):
    """The runs cannot be compared honestly. Messages are fixed text (no file content)."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CostEvidence(_Frozen):
    known_usd: str
    upper_bound_usd: str
    complete: bool
    parts: tuple[str, ...] = ("agent",)  # which cost records were found and added


class RunSide(_Frozen):
    label: str
    run_id: str
    verdict: Verdict
    trials: int
    outcomes: dict[str, int]
    critical_violations: int
    cost: CostEvidence | None


class AssertionDiff(_Frozen):
    assertion_id: str
    a: dict[str, int]
    b: dict[str, int]
    vacuous_a: int  # passed only because nothing checkable was said
    vacuous_b: int


class CaseComparison(_Frozen):
    case_id: str
    outcomes_a: dict[str, int]
    outcomes_b: dict[str, int]
    proven_failures_a: int
    proven_failures_b: int
    critical_a: int
    critical_b: int
    assertions: tuple[AssertionDiff, ...]
    label: Label


class RunComparison(_Frozen):
    source: str
    suite_id: str
    a: RunSide
    b: RunSide
    cases: tuple[CaseComparison, ...]
    regression_observed: bool
    coverage_notes: tuple[str, ...] = ()  # printed when groundedness-judge results are compared
    caveat: str = CAVEAT


def load_run(path: Path) -> tuple[RunResult, CostEvidence | None]:
    """A saved result plus the `cost.json` beside it, if there is one."""
    try:
        result = read_run_result(path)
    except (OSError, ValueError):
        raise ComparisonError(f"{path.name}: not a valid saved run result") from None
    cost_file = Path(path).with_name("cost.json")
    if not cost_file.exists():
        return result, None
    try:
        summary = CostSummary.model_validate_json(cost_file.read_text(encoding="utf-8"))
    except (OSError, ValidationError):
        raise ComparisonError("cost.json beside the result is not a valid cost record") from None
    judge: CostSummary | None = None
    judge_file = Path(path).with_name("judge_cost.json")
    if judge_file.exists():
        try:
            judge = CostSummary.model_validate_json(judge_file.read_text(encoding="utf-8"))
        except (OSError, ValidationError):
            raise ComparisonError("judge_cost.json is not a valid cost record") from None
    embedding_upper: Decimal | None = None
    embedding_file = Path(path).with_name("embedding_cost.json")
    if embedding_file.exists():
        try:
            embedding_upper = Decimal(
                str(json.loads(embedding_file.read_text(encoding="utf-8"))["upper_bound_usd"])
            )
        except (OSError, ValueError, KeyError, TypeError, InvalidOperation):
            raise ComparisonError("embedding_cost.json is not a valid cost record") from None
    return result, combine_costs(summary, judge, embedding_upper)


def combine_costs(
    agent: CostSummary, judge: CostSummary | None, embedding_upper_usd: Decimal | None
) -> CostEvidence:
    """One run's cost evidence from its parsed records (`None`: that record does not exist).

    Agent and judge costs add up exactly; embedding spend is only an upper bound, so any of it
    makes the total inexact. Shared by `load_run` and the CI gate (which validates the records
    itself), so both report the same figures.
    """
    known, upper, complete = agent.known_usd, agent.upper_bound_usd, agent.complete
    parts = ["agent"]
    if judge is not None:
        known, upper = known + judge.known_usd, upper + judge.upper_bound_usd
        complete = complete and judge.complete
        parts.append("judge")
    if embedding_upper_usd is not None:
        if embedding_upper_usd > 0:  # only an upper bound is known: the total is no longer exact
            upper, complete = upper + embedding_upper_usd, False
        parts.append("embeddings")
    return CostEvidence(
        known_usd=str(known),
        upper_bound_usd=str(upper),
        complete=complete,
        parts=tuple(parts),
    )


def _proven(trial: TrialResult) -> bool:
    return trial.proven_failure or trial.critical_violation or trial.outcome is TrialOutcome.FAILED


def _outcome_counts(trials: list[TrialResult]) -> dict[str, int]:
    return {o.value: sum(1 for t in trials if t.outcome is o) for o in TrialOutcome}


def _assertion_ids(trials: list[TrialResult]) -> set[str]:
    return {r.assertion_id for t in trials if t.evaluation for r in t.evaluation.results}


def _assertion_diffs(a: list[TrialResult], b: list[TrialResult]) -> tuple[AssertionDiff, ...]:
    def tally(trials: list[TrialResult], assertion_id: str) -> tuple[dict[str, int], int]:
        counts: dict[str, int] = {}
        vacuous = 0
        for trial in trials:
            for r in trial.evaluation.results if trial.evaluation else ():
                if r.assertion_id == assertion_id:
                    counts[r.outcome.value] = counts.get(r.outcome.value, 0) + 1
                    if isinstance(r.actual, dict) and r.actual.get("vacuous") is True:
                        vacuous += 1
        return counts, vacuous

    diffs = []
    for assertion_id in sorted(_assertion_ids(a) | _assertion_ids(b)):
        counts_a, vac_a = tally(a, assertion_id)
        counts_b, vac_b = tally(b, assertion_id)
        diffs.append(AssertionDiff(assertion_id=assertion_id, a=counts_a, b=counts_b,
                                   vacuous_a=vac_a, vacuous_b=vac_b))  # fmt: skip
    return tuple(diffs)


def _compare_case(case_id: str, a: list[TrialResult], b: list[TrialResult]) -> CaseComparison:
    ids_a, ids_b = _assertion_ids(a), _assertion_ids(b)
    if ids_a and ids_b and ids_a != ids_b:  # trials with no evaluation have no ids to compare
        raise ComparisonError(f"case {case_id}: the runs were judged by different assertions")
    proven_a, proven_b = sum(map(_proven, a)), sum(map(_proven, b))
    outcomes_a, outcomes_b = _outcome_counts(a), _outcome_counts(b)
    if proven_b > proven_a:
        label: Label = "observed_regression"
    elif proven_b < proven_a:
        label = "observed_fix"
    elif outcomes_a != outcomes_b:
        label = "changed"
    else:
        label = "unchanged"
    return CaseComparison(
        case_id=case_id,
        outcomes_a=outcomes_a,
        outcomes_b=outcomes_b,
        proven_failures_a=proven_a,
        proven_failures_b=proven_b,
        critical_a=sum(t.critical_violation for t in a),
        critical_b=sum(t.critical_violation for t in b),
        assertions=_assertion_diffs(a, b),
        label=label,
    )


def _side(label: str, result: RunResult, cost: CostEvidence | None) -> RunSide:
    return RunSide(
        label=label,
        run_id=result.run_id,
        verdict=result.verdict,
        trials=result.recorded_trials,
        outcomes={o.value: n for o, n in result.counts.items()},
        critical_violations=result.critical_violations,
        cost=cost,
    )


def compare_runs(
    a: RunResult,
    b: RunResult,
    *,
    label_a: str = "A",
    label_b: str = "B",
    cost_a: CostEvidence | None = None,
    cost_b: CostEvidence | None = None,
) -> RunComparison:
    if a.run_id == b.run_id:
        raise ComparisonError("both files are the same run")
    if a.source != b.source:
        raise ComparisonError(f"different sources ({a.source} vs {b.source}); never mixed")
    if a.suite_id != b.suite_id or a.case_ids != b.case_ids:
        raise ComparisonError("the runs used different suites or cases")
    if a.trials_per_case != b.trials_per_case:
        raise ComparisonError(
            f"different trials per case ({a.trials_per_case} vs {b.trials_per_case}); "
            "raw counts would not be comparable"
        )
    if a.status is not RunStatus.COMPLETED or b.status is not RunStatus.COMPLETED:
        raise ComparisonError("an incomplete run cannot be compared")
    cases = tuple(
        _compare_case(
            case_id,
            [t for t in a.trials if t.case_id == case_id],
            [t for t in b.trials if t.case_id == case_id],
        )
        for case_id in a.case_ids
    )
    return RunComparison(
        source=a.source,
        suite_id=a.suite_id,
        a=_side(label_a, a, cost_a),
        b=_side(label_b, b, cost_b),
        cases=cases,
        regression_observed=any(c.label == "observed_regression" for c in cases),
        coverage_notes=tuple(_coverage_notes(a, b)),
    )


def _counts(counts: dict[str, int]) -> str:
    return " ".join(f"{k} {v}" for k, v in counts.items() if v) or "-"


def _cost(cost: CostEvidence | None) -> str:
    if cost is None:
        return "no cost evidence"
    parts = "" if cost.parts == ("agent",) else f" [{' + '.join(cost.parts)}]"
    if cost.complete:
        return f"cost ${cost.known_usd}{parts}"
    return f"cost >= ${cost.known_usd}, <= ${cost.upper_bound_usd} (incomplete){parts}"


def _coverage_notes(*runs: RunResult) -> list[str]:
    """Stored coverage notes of groundedness-judge results (judge-selected claims only)."""
    notes = {
        str(r.actual["coverage"])
        for run in runs
        for t in run.trials
        if t.evaluation is not None
        for r in t.evaluation.results
        if r.kind == "groundedness_judge" and isinstance(r.actual, dict) and "coverage" in r.actual
    }
    return sorted(notes)


def _silent(counts: dict[str, int], vacuous: int) -> str:
    """Split passes into verified ones and ones where the agent said nothing checkable."""
    if not vacuous:
        return ""
    verified = counts.get("passed", 0) - vacuous
    return f" [verified {verified}, no checkable statement {vacuous}]"


def format_comparison(c: RunComparison) -> str:
    lines = [f"COMPARISON of saved runs | source {c.source} | suite {c.suite_id}"]
    for side in (c.a, c.b):
        lines.append(
            f"{side.label}: {side.run_id} | verdict {side.verdict.value} | trials {side.trials} | "
            f"{_counts(side.outcomes)} | critical {side.critical_violations} | {_cost(side.cost)}"
        )
    for case in c.cases:
        lines.append(f"{case.case_id}: {case.label}")
        lines.append(f"  {c.a.label}: {_counts(case.outcomes_a)} | critical {case.critical_a}")
        lines.append(f"  {c.b.label}: {_counts(case.outcomes_b)} | critical {case.critical_b}")
        for d in case.assertions:
            if d.a != d.b or d.vacuous_a or d.vacuous_b:
                side_a = f"{c.a.label} {_counts(d.a)}{_silent(d.a, d.vacuous_a)}"
                side_b = f"{c.b.label} {_counts(d.b)}{_silent(d.b, d.vacuous_b)}"
                lines.append(f"  assertion {d.assertion_id}: {side_a} | {side_b}")
    lines.append("regression observed: " + ("YES" if c.regression_observed else "no"))
    lines.extend(f"groundedness judge: {note}" for note in c.coverage_notes)
    lines.append(c.caveat)
    return "\n".join(lines)
