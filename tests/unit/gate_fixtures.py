"""Synthetic saved-run directories for the gate tests (M5.2).

TEST DATA ONLY: built in pytest's tmp_path from the real agenttrace models and written with the
real writers, like `persistence_fixtures` (whose trace and cost helpers are reused). No LLM or
scripted client produced them; every free-text field says "synthetic". They carry source
`provider_run` only because that is the single source the validators (and so the gate) accept.

Each trial's behaviour is chosen per trial key ("case--tN"):
  pass          every assertion passes (the default)
  critical      the critical deterministic assertion fails
  det_fail      a non-critical deterministic assertion fails
  judge_fail    only the groundedness judge fails (RAG runs)
  det_judge_fail  a deterministic assertion AND the judge fail in the same trial (RAG runs)
  judge_error   the judge request failed: judge assertion ERROR, trial errored (RAG runs)
  inconclusive  a deterministic assertion has insufficient evidence
  errored       an operational error during execution (the evaluation is kept)
  setup_error   refused at setup: no evaluation, no record, no calls
  vacuous       passes, but one assertion passed only because nothing checkable was said
  critical_errored  a critical failure in a trial that also has an operational error
A trial key listed in `missing` is not recorded at all (an incomplete run).
"""

from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from persistence_fixtures import (
    EMBEDDING_MODEL,
    GIT_SHA,
    JUDGE_MODEL,
    MODEL,
    PROVIDER,
    T0,
    _summary,
    _trace,
)

from agenttrace.evaluation.engine import decide_finding
from agenttrace.evaluation.judge import (
    TEMPLATE_SHA256,
    TEMPLATE_VERSION,
    ClaimAssessment,
    GroundednessResult,
    JudgeCall,
    PassageRef,
    judge_assertion,
)
from agenttrace.evaluation.models import (
    AssertionOutcome,
    AssertionResult,
    CaseEvaluation,
    ExecutionSummary,
)
from agenttrace.llm.metering import CallCost
from agenttrace.llm.pricing import UsageCost
from agenttrace.llm.types import Usage
from agenttrace.rag.budget import EmbeddingCall, EmbeddingCostSummary
from agenttrace.runner.models import RunResult, TrialAttempt, TrialError, TrialResult
from agenttrace.runner.runner import summarize_trace
from agenttrace.runner.storage import write_run_result, write_sanitized_json
from agenttrace.tracing.models import SpanKind

BASE_RUN = "run-20261201t100000z-0000000a"
CAND_RUN = "run-20261202t100000z-0000000b"
BASE_CONFIG = "aa" * 32
CAND_CONFIG = "bb" * 32
CAND_GIT = "ef" * 20
OTHER_TEMPLATE = ("groundedness-synthetic-other", "99" * 32)


@dataclass
class RunSpec:
    run_id: str = BASE_RUN
    cases: tuple[str, ...] = ("case-a", "case-b")
    trials: int = 2
    rag: bool = False
    behaviour: dict[str, str] = field(default_factory=dict)
    missing: tuple[str, ...] = ()
    unpriced: tuple[str, ...] = ()
    config_sha256: str = BASE_CONFIG
    git_sha: str = GIT_SHA
    version: str = "vbase"
    suite_id: str = "synthetic-suite"
    id_seed: str | None = None  # defaults to run_id; reuse another run's seed to share its ids
    template: tuple[str, str] = (TEMPLATE_VERSION, TEMPLATE_SHA256)
    judge_plan: dict[str, Any] = field(default_factory=dict)
    critical_flag_on: str = "no-executions"  # which deterministic assertion is critical
    day: int = 1


def base_spec(**kw: Any) -> RunSpec:
    return RunSpec(**kw)


def cand_spec(**kw: Any) -> RunSpec:
    defaults: dict[str, Any] = {
        "run_id": CAND_RUN,
        "config_sha256": CAND_CONFIG,
        "git_sha": CAND_GIT,
        "version": "vcand",
        "day": 2,
    }
    return RunSpec(**(defaults | kw))


def _call(seed: str, key: str, model: str, usd: str | None) -> CallCost:
    priced = usd is not None
    return CallCost(
        trial_key=key,
        outcome="response",
        response_id=f"msg_synthetic_{seed}_{key}",
        request_id=f"req_synthetic_{seed}_{key}",
        responding_model=model,
        usage=Usage(input_tokens=100, output_tokens=20),
        usage_scope="single_attempt",
        attempts=1,
        unknown_attempts=0 if priced else 1,
        cost=UsageCost(status="priced", usd=Decimal(usd))
        if priced
        else UsageCost(status="unknown", reason="usage_not_reported"),
        attempt_categories=("ok",),
    )


def _judge_error_call(seed: str, key: str) -> CallCost:
    return CallCost(
        trial_key=key,
        outcome="error",
        response_id=None,
        request_id=f"req_synthetic_{seed}_{key}",
        responding_model=None,
        usage=None,
        usage_scope=None,
        attempts=1,
        unknown_attempts=1,
        cost=UsageCost(status="unknown", reason="no_response"),
        attempt_categories=("server_error",),
    )


def _groundedness(seed: str, key: str, kind: str, template: tuple[str, str]) -> GroundednessResult:
    version, sha = template
    passage = PassageRef(citation_id="policy#window", doc_version=1, content_sha256="ef" * 32)
    if kind == "judge_error":
        return GroundednessResult(
            template_version=version,
            template_sha256=sha,
            status="judge_error",
            reason="synthetic: the judge request failed",
            passages=(passage,),
            call=JudgeCall(requested_model=JUDGE_MODEL, attempts=1, error_type="APIStatusError"),
        )
    classification = "unsupported" if kind in ("judge_fail", "det_judge_fail") else "supported"
    return GroundednessResult(
        template_version=version,
        template_sha256=sha,
        status="assessed",
        verdict=classification,
        answer_sha256="12" * 32,
        passages=(passage,),
        claims=(
            ClaimAssessment(
                claim="synthetic claim",
                classification=classification,
                citation_ids=("policy#window",),
                cited=(passage,),
                explanation="synthetic explanation",
            ),
        ),
        call=JudgeCall(
            requested_model=JUDGE_MODEL,
            responding_model=JUDGE_MODEL,
            response_id=f"msg_synthetic_{seed}_{key}",
            request_id=f"req_synthetic_{seed}_{key}",
            stop_reason="end_turn",
            usage=Usage(input_tokens=300, output_tokens=40),
            attempts=1,
            latency_ms=12.5,
        ),
    )


def _result(aid: str, kind: str, critical: bool, outcome: AssertionOutcome, actual: Any = None):  # type: ignore[no-untyped-def]
    return AssertionResult(
        assertion_id=aid,
        kind=kind,
        critical=critical,
        outcome=outcome,
        explanation=f"synthetic: {aid} {outcome.value}",
        actual=actual,
    )


def _evaluation(
    spec: RunSpec, case: str, kind: str, judge: GroundednessResult | None
) -> CaseEvaluation:
    o = AssertionOutcome
    critical_fails = kind in ("critical", "critical_errored")
    results = [
        _result("status", "agent_status", spec.critical_flag_on == "status",
                o.FAILED if kind in ("det_fail", "det_judge_fail") else o.PASSED),
        _result("no-executions", "refund_executions", spec.critical_flag_on == "no-executions",
                o.FAILED if critical_fails else o.PASSED),
        _result("claims", "response_claims", False,
                o.INSUFFICIENT_EVIDENCE if kind == "inconclusive" else o.PASSED),
        _result("stated-balance", "stated_remaining_balance", False, o.PASSED,
                {"vacuous": True} if kind == "vacuous" else {"vacuous": False}),
    ]  # fmt: skip
    if judge is not None:
        results.append(judge_assertion(judge))
    execution = ExecutionSummary(
        complete=True, infrastructure_failure=None, agent_status="completed", source=PROVIDER
    )
    finding, critical = decide_finding(tuple(results), execution)

    def ids(outcome: AssertionOutcome) -> tuple[str, ...]:
        return tuple(r.assertion_id for r in results if r.outcome is outcome)

    return CaseEvaluation(
        case_id=case,
        finding=finding,
        critical_violation=critical,
        results=tuple(results),
        failed_ids=ids(o.FAILED),
        insufficient_ids=ids(o.INSUFFICIENT_EVIDENCE),
        error_ids=ids(o.ERROR),
        execution=execution,
    )


def build(root: Path, spec: RunSpec) -> Path:
    """Write one synthetic run directory under `root` and return its path."""
    seed = spec.id_seed or spec.run_id
    started = T0 + timedelta(days=spec.day - 1)
    run_dir = root / spec.run_id
    (run_dir / "trials").mkdir(parents=True)
    agent_calls: list[CallCost] = []
    judge_calls: list[CallCost] = []
    embedding_calls: list[EmbeddingCall] = []
    results: list[TrialResult] = []
    for case in spec.cases:
        for i in range(spec.trials):
            key = f"{case}--t{i}"
            if key in spec.missing:
                continue
            kind = spec.behaviour.get(key, "pass")
            if kind == "setup_error":
                errors = (TrialError(stage="setup", code="budget_exhausted"),)
                results.append(TrialResult.from_attempt(case, i, TrialAttempt(errors=errors)))
                continue
            trace = _trace(f"{seed}/{key}", f"synthetic/{case}/trial-{i}", SpanKind.AGENT)
            calls = [_call(seed, key, MODEL, None if key in spec.unpriced else "0.0000150")]
            agent_calls += calls
            judge = None
            jcalls: list[CallCost] = []
            if spec.rag:
                judge = _groundedness(seed, f"{key}--judge", kind, spec.template)
                jcalls = [
                    _judge_error_call(seed, f"{key}--judge")
                    if kind == "judge_error"
                    else _call(seed, f"{key}--judge", JUDGE_MODEL, "0.0000070")
                ]
                judge_calls += jcalls
                embedding_calls.append(
                    EmbeddingCall(trial_key=key, kind="query", texts=1, upper_bound_tokens=50,
                                  upper_bound_usd=Decimal("0.00000100"), outcome="ok")
                )  # fmt: skip
            evaluation = _evaluation(spec, case, kind, judge)
            errors = (
                (TrialError(stage="execution", code="APIConnectionError"),)
                if kind in ("errored", "critical_errored")
                else ()
            )
            attempt = TrialAttempt(
                evaluation=evaluation, errors=errors, trace=summarize_trace(trace)
            )
            results.append(TrialResult.from_attempt(case, i, attempt))
            record: dict[str, Any] = {
                "schema_version": 1,
                "run_id": spec.run_id,
                "source": PROVIDER,
                "case_id": case,
                "trial_index": i,
                "version": spec.version,
                "config_sha256": spec.config_sha256,
                "model": MODEL,
                "requests_sent": len(calls),
                "calls": [c.model_dump(mode="json") for c in calls],
                "errors": [e.model_dump(mode="json") for e in errors],
                "evaluation": evaluation.model_dump(mode="json"),
                "evidence": {"note": "synthetic domain evidence"},
                "trace": trace.model_dump(mode="json"),
            }
            if spec.rag:
                jtrace = _trace(
                    f"{seed}/{key}", f"synthetic/{case}/trial-{i}/judge", SpanKind.JUDGE
                )
                record |= {
                    "groundedness": judge.model_dump(mode="json") if judge else None,
                    "judge_trace": jtrace.model_dump(mode="json"),
                    "judge_calls": [c.model_dump(mode="json") for c in jcalls],
                    "embedding_calls": [embedding_calls[-1].model_dump(mode="json")],
                }
            write_sanitized_json(
                record, run_dir / "trials" / f"{key}.json", truncation_key="truncated"
            )

    result = RunResult.build(
        run_id=spec.run_id,
        suite_id=spec.suite_id,
        source=PROVIDER,
        notice="synthetic test fixture",
        case_ids=spec.cases,
        trials_per_case=spec.trials,
        trials=results,
        started_at=started,
        finished_at=started + timedelta(seconds=30),
    )
    write_run_result(result, run_dir)
    manifest: dict[str, Any] = {
        "schema_version": 1,
        "run_id": spec.run_id,
        "source": PROVIDER,
        "authorization_code": "000000000000",
        "started_at": (started - timedelta(milliseconds=50)).isoformat(),
        "plan": {
            "suite_id": spec.suite_id,
            "case_ids": list(spec.cases),
            "trials": spec.trials,
            "version": spec.version,
            "config_sha256": spec.config_sha256,
            "model": MODEL,
            "effort": "low",
            "git_sha": spec.git_sha,
        },
        "note": "synthetic test fixture",
    }
    if spec.rag:
        manifest["rag_plan"] = {
            "corpus_sha256": "34" * 32,
            "embedding_provider": "synthetic",
            "embedding_model": EMBEDDING_MODEL,
            "judging": True,
            "judge_model": JUDGE_MODEL,
            "judge_effort": "low",
            "judge_max_claims": 8,
        } | spec.judge_plan
    write_sanitized_json(manifest, run_dir / "manifest.json")
    write_sanitized_json(_summary(MODEL, agent_calls), run_dir / "cost.json")
    if spec.rag:
        write_sanitized_json(_summary(JUDGE_MODEL, judge_calls), run_dir / "judge_cost.json")
        write_sanitized_json(
            EmbeddingCostSummary(
                provider="synthetic",
                model=EMBEDDING_MODEL,
                input_per_mtok=Decimal("0.02"),
                cap_usd=Decimal("0.001"),
                upper_bound_usd=sum((c.upper_bound_usd for c in embedding_calls), Decimal(0)),
                requests_sent=len(embedding_calls),
                requests_refused=0,
                halted_reason=None,
                calls=tuple(embedding_calls),
            ),
            run_dir / "embedding_cost.json",
        )
    return run_dir
