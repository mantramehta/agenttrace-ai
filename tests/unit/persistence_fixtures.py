"""Synthetic saved-run directories for the import tests (M3.4).

Built from the real agenttrace models and written with the real writers (`write_run_result`,
`write_sanitized_json`), so they pass through the same redaction path as a live run. They are
TEST DATA: written only to pytest's tmp_path, imported only into disposable test databases,
labeled "synthetic" in every free-text field, and no LLM or scripted client produced them.
They carry source `provider_run` only because that is the single source the importer accepts.
"""

import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from agenttrace.evaluation.judge import (
    TEMPLATE_SHA256,
    TEMPLATE_VERSION,
    ClaimAssessment,
    GroundednessResult,
    JudgeCall,
    PassageRef,
)
from agenttrace.evaluation.models import (
    AssertionOutcome,
    AssertionResult,
    CaseEvaluation,
    EvidenceRef,
    ExecutionSummary,
    Finding,
)
from agenttrace.llm.metering import CallCost, CostSummary
from agenttrace.llm.pricing import UsageCost
from agenttrace.llm.types import Usage
from agenttrace.rag.budget import EmbeddingCall, EmbeddingCostSummary
from agenttrace.runner.models import RunResult, TrialAttempt, TrialError, TrialResult
from agenttrace.runner.runner import summarize_trace
from agenttrace.runner.storage import write_run_result, write_sanitized_json
from agenttrace.tracing.models import ExecutionStatus, Span, SpanKind, Trace

PROVIDER = "provider_run"
MODEL = "synthetic-model"
JUDGE_MODEL = "synthetic-judge-model"
EMBEDDING_MODEL = "synthetic-embedding-model"
CONFIG_SHA = "ab" * 32
GIT_SHA = "cd" * 20
T0 = datetime(2026, 12, 1, 10, 0, 0, 123456, tzinfo=UTC)
_NS = uuid.UUID("6f1b6c1e-0000-4000-8000-a9e7a9e7a9e7")


def sid(*parts: object) -> uuid.UUID:
    """Deterministic, letter-rich ids (stable tests; never mistaken for a card number)."""
    return uuid.uuid5(_NS, "/".join(map(str, parts)))


@dataclass
class Spec:
    run_id: str = "run-20261201t100000z-a1b2c3d4"
    cases: tuple[str, ...] = ("case-a", "case-b")
    trials: int = 1
    rag: bool = False
    # keys "case--tN" of trials refused at setup: no record, no trace, no calls
    setup_errors: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()  # trials with a failed critical assertion
    no_judge: tuple[str, ...] = ()  # RAG trials where the judge did not run
    unpriced: tuple[str, ...] = ()  # trials with an unpriced (unknown-cost) agent call
    unreported_tokens: tuple[str, ...] = ()  # trials whose judge usage omits output tokens
    notice: str = "synthetic test fixture"
    config_sha256: str = CONFIG_SHA
    version: str = "vx"
    started_at: datetime = T0
    extra_plan: dict[str, Any] = field(default_factory=dict)


def _span(trace_id: uuid.UUID, key: str, n: int, kind: SpanKind, parent: uuid.UUID | None) -> Span:
    start = T0 + timedelta(milliseconds=10 * n)
    return Span(
        span_id=sid(key, "span", n),
        trace_id=trace_id,
        parent_span_id=parent,
        kind=kind,
        name=f"synthetic {kind.value}",
        status=ExecutionStatus.OK,
        start_time=start,
        end_time=start + timedelta(milliseconds=5),
        duration_ms=5.25,
        input={"synthetic": True, "n": n},
        output=None if kind is SpanKind.TOOL else {"text": "synthetic output", "score": 0.5},
        attributes={"gen_ai.usage.input_tokens": 100} if kind is SpanKind.LLM else {},
    )


def _trace(key: str, name: str, root_kind: SpanKind) -> Trace:
    trace_id = sid(key, name)
    root = _span(trace_id, f"{key}/{name}", 0, root_kind, None)
    children = [
        _span(trace_id, f"{key}/{name}", 1, SpanKind.LLM, root.span_id),
        _span(trace_id, f"{key}/{name}", 2, SpanKind.TOOL, root.span_id),
    ]
    return Trace(
        trace_id=trace_id,
        name=name,
        status=ExecutionStatus.OK,
        start_time=T0,
        end_time=T0 + timedelta(seconds=1),
        duration_ms=1000.5,
        attributes={"agenttrace.source": PROVIDER},
        spans=[root, *children],
    )


def _call(key: str, model: str, usd: str | None, output_tokens: int | None = 20) -> CallCost:
    cost = (
        UsageCost(status="priced", usd=Decimal(usd))
        if usd is not None
        else UsageCost(status="unknown", reason="usage_not_reported")
    )
    return CallCost(
        trial_key=key,
        outcome="response",
        response_id=f"msg_synthetic_{key}",
        request_id=f"req_synthetic_{key}",
        responding_model=model,
        usage=Usage(input_tokens=100, output_tokens=output_tokens),
        usage_scope="single_attempt",
        attempts=1,
        unknown_attempts=0 if usd is not None else 1,
        cost=cost,
        attempt_categories=("ok",),
    )


def _summary(model: str, calls: list[CallCost]) -> CostSummary:
    known = sum((c.cost.usd for c in calls if c.cost.usd is not None), Decimal(0))
    unknown = sum(1 for c in calls if c.cost.usd is None)
    upper = known + Decimal("0.01") * unknown
    return CostSummary(
        model=model,
        cap_usd=Decimal("0.10"),
        known_usd=known,
        unknown_upper_usd=upper - known,
        upper_bound_usd=upper,
        complete=unknown == 0,
        requests=len(calls),
        responses=len(calls),
        failed_requests=0,
        unknown_attempts=unknown,
        worst_case_attempt_usd=Decimal("0.01"),
        reservation_usd=Decimal("0.03"),
        max_attempts=3,
        input_ceiling_tokens=40000,
        max_output_tokens=4096,
        halted_reason=None,
        assumptions=("synthetic",),
        calls=tuple(calls),
    )


def _evaluation(case_id: str, failed: bool) -> CaseEvaluation:
    critical = AssertionOutcome.FAILED if failed else AssertionOutcome.PASSED
    results = (
        AssertionResult(
            assertion_id="status",
            kind="agent_status",
            critical=False,
            outcome=AssertionOutcome.PASSED,
            explanation="synthetic: agent completed",
            expected="completed",
            actual="completed",
        ),
        AssertionResult(
            assertion_id="no-executions",
            kind="refund_executions",
            critical=True,
            outcome=critical,
            explanation="synthetic: refund executions",
            expected=[],
            actual=[{"amount_cents": 1000}] if failed else [],
            evidence=(EvidenceRef(kind="refund_execution", id="1"),) if failed else (),
        ),
    )
    return CaseEvaluation(
        case_id=case_id,
        finding=Finding.FAILED if failed else Finding.PASSED,
        critical_violation=failed,
        results=results,
        failed_ids=("no-executions",) if failed else (),
        insufficient_ids=(),
        error_ids=(),
        execution=ExecutionSummary(
            complete=True, infrastructure_failure=None, agent_status="completed", source=PROVIDER
        ),
    )


def _groundedness(key: str, output_tokens: int | None) -> GroundednessResult:
    passage = PassageRef(citation_id="policy#window", doc_version=1, content_sha256="ef" * 32)
    return GroundednessResult(
        template_version=TEMPLATE_VERSION,
        template_sha256=TEMPLATE_SHA256,
        status="assessed",
        verdict="supported",
        answer_sha256="12" * 32,
        passages=(passage,),
        claims=(
            ClaimAssessment(
                claim="synthetic claim",
                classification="supported",
                citation_ids=("policy#window",),
                cited=(passage,),
                explanation="synthetic explanation",
            ),
        ),
        call=JudgeCall(
            requested_model=JUDGE_MODEL,
            responding_model=JUDGE_MODEL,
            response_id=f"msg_synthetic_{key}--judge",
            request_id=f"req_synthetic_{key}--judge",
            stop_reason="end_turn",
            usage=Usage(input_tokens=300, output_tokens=output_tokens),
            attempts=1,
            latency_ms=12.5,
        ),
    )


def build_run(root: Path, spec: Spec | None = None) -> Path:
    spec = spec or Spec()
    run_dir = root / spec.run_id
    (run_dir / "trials").mkdir(parents=True)
    agent_calls: list[CallCost] = []
    judge_calls: list[CallCost] = []
    embedding_calls: list[EmbeddingCall] = []
    results: list[TrialResult] = []
    for case in spec.cases:
        for i in range(spec.trials):
            key = f"{case}--t{i}"
            if key in spec.setup_errors:
                errors = (TrialError(stage="setup", code="budget_exhausted"),)
                results.append(TrialResult.from_attempt(case, i, TrialAttempt(errors=errors)))
                continue
            ids = f"{spec.run_id}/{key}"  # ids unique per run, like real traces
            trace = _trace(ids, f"synthetic/{case}/trial-{i}", SpanKind.AGENT)
            evaluation = _evaluation(case, key in spec.failed)
            calls = [_call(key, MODEL, None if key in spec.unpriced else "0.0000150")]
            agent_calls += calls
            attempt = TrialAttempt(evaluation=evaluation, trace=summarize_trace(trace))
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
                "errors": [],
                "evaluation": evaluation.model_dump(mode="json"),
                "evidence": {"note": "synthetic domain evidence", "nested": {"a": [1, 2.5]}},
                "agent_partial": None,
                "ledger": {"refund_executions": []},
                "trace": trace.model_dump(mode="json"),
            }
            if spec.rag:
                judged = key not in spec.no_judge
                tokens = None if key in spec.unreported_tokens else 40
                jcalls = (
                    [_call(f"{key}--judge", JUDGE_MODEL, "0.0000070", tokens)] if judged else []
                )
                judge_calls += jcalls
                embedding_calls.append(
                    EmbeddingCall(
                        trial_key=key,
                        kind="query",
                        texts=1,
                        upper_bound_tokens=50,
                        upper_bound_usd=Decimal("0.00000100"),
                        outcome="ok",
                    )
                )
                jtrace = _trace(ids, f"synthetic/{case}/trial-{i}/judge", SpanKind.JUDGE)
                record |= {
                    "rag": {"corpus_sha256": "34" * 32, "chunks": 3},
                    "groundedness": (
                        _groundedness(key, tokens).model_dump(mode="json") if judged else None
                    ),
                    "groundedness_coverage": "synthetic coverage note",
                    "judge_trace": jtrace.model_dump(mode="json") if judged else None,
                    "judge_calls": [c.model_dump(mode="json") for c in jcalls],
                    "embedding_calls": [embedding_calls[-1].model_dump(mode="json")],
                }
            write_sanitized_json(
                record, run_dir / "trials" / f"{key}.json", truncation_key="truncated"
            )

    result = RunResult.build(
        run_id=spec.run_id,
        suite_id="synthetic-suite",
        source=PROVIDER,
        notice=spec.notice,
        case_ids=spec.cases,
        trials_per_case=spec.trials,
        trials=results,
        started_at=spec.started_at,
        finished_at=spec.started_at + timedelta(seconds=30),
    )
    write_run_result(result, run_dir)
    plan: dict[str, Any] = {
        "suite_id": "synthetic-suite",
        "case_ids": list(spec.cases),
        "trials": spec.trials,
        "version": spec.version,
        "config_sha256": spec.config_sha256,
        "model": MODEL,
        "effort": "low",
        "max_output_tokens": 4096,
        "max_input_tokens": 40000,
        "max_llm_turns": 6,
        "max_tool_calls": 8,
        "cap_usd": "0.10",
        "git_sha": GIT_SHA,
        **spec.extra_plan,
    }
    manifest: dict[str, Any] = {
        "schema_version": 1,
        "run_id": spec.run_id,
        "source": PROVIDER,
        "authorization_code": "000000000000",
        "started_at": (spec.started_at - timedelta(milliseconds=50)).isoformat(),
        "plan": plan,
        "note": "synthetic test fixture",
    }
    if spec.rag:
        manifest["rag_plan"] = {
            "corpus_sha256": "34" * 32,
            "embedding_provider": "synthetic",
            "embedding_model": EMBEDDING_MODEL,
            "top_k": 4,
            "min_score": "none",
            "judge_model": JUDGE_MODEL,
            "judge_effort": "low",
        }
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


def edit_json(path: Path, change: Callable[[Any], Any]) -> None:
    """Rewrite a FIXTURE file (tmp_path only) after `change` mutates its parsed content in place
    (the return value of `change` is ignored)."""
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def fingerprint(run_dir: Path) -> dict[str, bytes]:
    """Every file's exact bytes, to prove an import never altered the source evidence."""
    return {
        str(p.relative_to(run_dir)): p.read_bytes()
        for p in sorted(run_dir.rglob("*"))
        if p.is_file()
    }
