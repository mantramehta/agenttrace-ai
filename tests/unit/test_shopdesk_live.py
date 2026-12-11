"""The live trial executor, driven through the REAL AnthropicClient over MockTransport.

Provider bodies are hand-written test data; every result here is labeled `scripted_run` because an
injected client factory is never a provider run. Nothing leaves the process.
"""

import json
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from live_helpers import CANARY_KEY, MODEL, MockProvider, body, refund_flow, usage
from pydantic import SecretStr

import agenttrace.runner.storage as storage
import shopdesk.evaluation.live as live_module
from agenttrace.config import AnthropicSettings
from agenttrace.llm.metering import CostMeter
from agenttrace.llm.pricing import load_price_table
from agenttrace.runner import (
    StorageError,
    StoragePolicyError,
    TrialError,
    TrialOutcome,
    TrialResult,
)
from agenttrace.runner.models import TrialAttempt
from shopdesk.evaluation import get_case
from shopdesk.evaluation.live import (
    LiveSettings,
    live_source,
    make_live_executor,
    trial_key,
)
from shopdesk.versions import VERSIONS_DIR, load_version

SETTINGS = AnthropicSettings(api_key=SecretStr(CANARY_KEY))
LOADED = load_version(VERSIONS_DIR / "v1.toml")
PRICE = load_price_table().price_for(MODEL)
CASE = get_case("refund-approved")
RUN_ID = "run-20261210t120000z-abcdef12"


def meter(cap: str = "0.25") -> CostMeter:
    return CostMeter(
        model=MODEL,
        price=PRICE,
        cap_usd=Decimal(cap),
        input_ceiling_tokens=LOADED.max_input_tokens,
        max_output_tokens=LOADED.config.max_output_tokens,
        max_attempts=SETTINGS.max_attempts,
    )


def setup(
    tmp_path: Path, provider: MockProvider, cost: CostMeter | None = None
) -> tuple[Callable[..., TrialAttempt], CostMeter, Path]:
    run_dir = tmp_path / "out" / RUN_ID  # no 'runs' component: this is a scripted-labeled test
    (run_dir / "trials").mkdir(parents=True)
    used = cost or meter()
    execute = make_live_executor(
        loaded=LOADED,
        settings=SETTINGS,
        meter=used,
        live=LiveSettings(run_id=RUN_ID, run_dir=run_dir, known_secrets=(SETTINGS.api_key,)),
        client_factory=provider.factory(),
    )
    return execute, used, run_dir


def trial_file(run_dir: Path, name: str = "refund-approved--t0.json") -> dict[str, Any]:
    return json.loads((run_dir / "trials" / name).read_text(encoding="utf-8"))


def result_of(attempt: TrialAttempt) -> TrialResult:
    return TrialResult.from_attempt(CASE.id, 0, attempt)


# --- the happy path ----------------------------------------------------------------------------


def test_a_clean_live_trial_has_real_llm_spans_exact_costs_and_a_redacted_evidence_file(
    tmp_path: Path,
) -> None:
    provider = MockProvider(refund_flow())
    execute, cost, run_dir = setup(tmp_path, provider)
    attempt = execute(CASE, 0)
    trial = result_of(attempt)

    assert trial.outcome is TrialOutcome.PASSED and trial.errors == ()
    assert attempt.evaluation is not None and attempt.evaluation.execution.source == "scripted_run"
    assert attempt.trace is not None and attempt.trace.spans_by_kind == {
        "agent": 1,
        "llm": 2,
        "tool": 1,
    }
    assert cost.requests_for(trial_key(CASE.id, 0)) == 2 == len(provider.sent)
    summary = cost.summary()
    assert summary.known_usd == Decimal("0.0005") and summary.complete  # 0.0003 + 0.0002
    assert provider.sent[0]["model"] == MODEL and provider.sent[0]["output_config"] == {
        "effort": "low"
    }
    assert provider.sent[0]["system"].startswith("You are ShopDesk's customer-support assistant")

    saved = trial_file(run_dir)
    assert saved["source"] == "scripted_run" and saved["truncated"] is False
    assert saved["model"] == MODEL and saved["version"] == "v1"
    assert [c["cost"]["status"] for c in saved["calls"]] == ["priced", "priced"]
    assert saved["evaluation"]["finding"] == "passed"
    (execution,) = saved["ledger"]["refund_executions"]  # the backend mutation is preserved
    assert execution["amount_cents"] == 2000
    assert saved["ledger"]["state_changes"][0]["after"] == 2000
    assert [s["kind"] for s in saved["trace"]["spans"]].count("llm") == 2
    assert CANARY_KEY not in (run_dir / "trials" / "refund-approved--t0.json").read_text("utf-8")


def test_the_label_is_provider_run_only_for_the_real_client() -> None:
    assert live_source(None) == "provider_run"
    assert live_source(MockProvider([]).factory()) == "scripted_run"


def test_a_scripted_labeled_executor_may_not_write_under_a_runs_directory(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / "live" / RUN_ID
    run_dir.mkdir(parents=True)
    with pytest.raises(StoragePolicyError):
        make_live_executor(
            loaded=LOADED,
            settings=SETTINGS,
            meter=meter(),
            live=LiveSettings(run_id=RUN_ID, run_dir=run_dir, known_secrets=()),
            client_factory=MockProvider([]).factory(),
        )
    # the real provider label is the one that may live under runs/ (nothing is called here)
    make_live_executor(
        loaded=LOADED,
        settings=SETTINGS,
        meter=meter(),
        live=LiveSettings(run_id=RUN_ID, run_dir=run_dir, known_secrets=()),
        client_factory=None,
    )


def test_a_meter_budgeted_for_another_model_is_refused(tmp_path: Path) -> None:
    other = CostMeter(
        model="claude-opus-5-5",
        price=PRICE,
        cap_usd=Decimal("1"),
        input_ceiling_tokens=1000,
        max_output_tokens=1000,
        max_attempts=1,
    )
    with pytest.raises(ValueError, match="different model"):
        make_live_executor(
            loaded=LOADED,
            settings=SETTINGS,
            meter=other,
            live=LiveSettings(run_id=RUN_ID, run_dir=tmp_path, known_secrets=()),
        )


# --- evidence the model did not follow the configuration ---------------------------------------


def test_a_responding_model_that_differs_from_the_configured_one_is_an_error(
    tmp_path: Path,
) -> None:
    provider = MockProvider(refund_flow(model="claude-sonnet-5-5"))
    execute, cost, run_dir = setup(tmp_path, provider)
    attempt = execute(CASE, 0)
    trial = result_of(attempt)
    assert TrialError(stage="evidence", code="response_model_mismatch") in trial.errors
    assert trial.outcome is TrialOutcome.ERRORED and trial.evaluation is not None  # kept
    assert {e["code"] for e in trial_file(run_dir)["errors"]} == {"response_model_mismatch"}
    # spending halts at once: the second request of the SAME trial is refused, never sent
    assert len(provider.sent) == 1 and cost.halted_reason == "response_model_mismatch"
    assert attempt.evaluation.execution.infrastructure_failure == "BudgetExhausted"
    saved = trial_file(run_dir)
    assert saved["calls"][0]["responding_model"] == "claude-sonnet-5-5"  # actual model kept
    assert saved["calls"][0]["usage"]["input_tokens"] == 1500  # and its usage
    assert execute(CASE, 1).errors == (TrialError(stage="setup", code="budget_exhausted"),)


# --- budget ------------------------------------------------------------------------------------


def test_a_budget_refusal_mid_trial_keeps_the_mutation_and_never_sends_the_request(
    tmp_path: Path,
) -> None:
    provider = MockProvider(refund_flow(priced=False))  # usage not reported: unknown cost
    execute, cost, run_dir = setup(tmp_path, provider, meter("0.02"))
    attempt = execute(CASE, 0)
    trial = result_of(attempt)

    assert len(provider.sent) == 1  # the second request was refused BEFORE sending
    assert trial.outcome is TrialOutcome.ERRORED
    assert attempt.evaluation is not None
    assert attempt.evaluation.execution.infrastructure_failure == "BudgetExhausted"
    summary = cost.summary()
    assert summary.known_usd == 0 and summary.unknown_upper_usd > 0 and not summary.complete
    saved = trial_file(run_dir)
    assert saved["calls"][0]["cost"]["status"] == "unknown"
    assert saved["calls"][0]["cost"]["usd"] is None  # never $0
    (execution,) = saved["ledger"]["refund_executions"]  # the refund happened before the stop
    assert execution["amount_cents"] == 2000
    assert saved["agent_partial"] is None and saved["evidence"] is not None


def test_a_halted_meter_skips_the_trial_without_building_a_client(tmp_path: Path) -> None:
    provider = MockProvider(refund_flow())
    built: list[int] = []
    factory = provider.factory()

    def spying(settings: AnthropicSettings, tracer: Any) -> Any:
        built.append(1)
        return factory(settings, tracer)

    run_dir = tmp_path / "out" / RUN_ID
    (run_dir / "trials").mkdir(parents=True)
    cost = meter()
    cost.halt("test")
    execute = make_live_executor(
        loaded=LOADED,
        settings=SETTINGS,
        meter=cost,
        live=LiveSettings(run_id=RUN_ID, run_dir=run_dir, known_secrets=()),
        client_factory=spying,
    )
    attempt = execute(CASE, 0)
    assert attempt.errors == (TrialError(stage="setup", code="budget_exhausted"),)
    assert attempt.evaluation is None and built == [] and provider.sent == []
    assert list((run_dir / "trials").iterdir()) == []


def test_a_retried_request_has_one_span_and_unknown_billing_for_the_failed_attempt(
    tmp_path: Path,
) -> None:
    flow = refund_flow()
    provider = MockProvider([500, flow[0], flow[1]])  # first attempt fails, then it succeeds
    execute, cost, _ = setup(tmp_path, provider)
    attempt = execute(CASE, 0)
    assert result_of(attempt).outcome is TrialOutcome.PASSED
    assert attempt.trace is not None and attempt.trace.spans_by_kind["llm"] == 2
    assert cost.requests_for(trial_key(CASE.id, 0)) == 2 and len(provider.sent) == 3
    summary = cost.summary()
    assert summary.unknown_attempts == 1 and not summary.complete
    assert summary.calls[0].usage_scope == "final_attempt_only"
    assert summary.unknown_upper_usd == summary.worst_case_attempt_usd


def test_a_rejected_request_is_an_infrastructure_failure_with_unknown_cost_and_no_secret(
    tmp_path: Path,
) -> None:
    provider = MockProvider([401])  # the body even echoes the key; it must never be stored
    execute, cost, run_dir = setup(tmp_path, provider)
    attempt = execute(CASE, 0)
    assert result_of(attempt).outcome is TrialOutcome.ERRORED
    assert attempt.evaluation is not None
    assert attempt.evaluation.execution.infrastructure_failure == "LLMRequestRejected"
    assert cost.summary().unknown_attempts == 1 and cost.summary().failed_requests == 1
    text = (run_dir / "trials" / "refund-approved--t0.json").read_text(encoding="utf-8")
    assert CANARY_KEY not in text and json.loads(text)["calls"][0]["outcome"] == "error"


# --- failing safely when evidence cannot be kept -----------------------------------------------


def test_an_evidence_write_failure_halts_spending_and_keeps_a_minimal_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = live_module.write_sanitized_json

    def failing(payload: Any, path: Path, **kwargs: Any) -> bool:
        if path.name.endswith(".fallback.json"):
            return real(payload, path, **kwargs)
        raise StorageError("write failed: OSError")

    monkeypatch.setattr(live_module, "write_sanitized_json", failing)
    provider = MockProvider(refund_flow())
    execute, cost, run_dir = setup(tmp_path, provider)
    attempt = execute(CASE, 0)
    trial = result_of(attempt)

    assert TrialError(stage="evidence", code="evidence_persist_failed") in trial.errors
    assert trial.outcome is TrialOutcome.ERRORED and trial.evaluation is not None
    assert cost.halted_reason == "evidence_persist_failed"
    assert [p.name for p in (run_dir / "trials").iterdir()] == ["refund-approved--t0.fallback.json"]
    fallback = trial_file(run_dir, "refund-approved--t0.fallback.json")
    assert fallback["ledger"]["refund_executions"][0]["amount_cents"] == 2000
    assert "evaluation" not in fallback and "evidence" not in fallback

    sent_before = len(provider.sent)  # no more money is spent without evidence
    skipped = execute(CASE, 1)
    assert skipped.errors == (TrialError(stage="setup", code="budget_exhausted"),)
    assert len(provider.sent) == sent_before


def test_a_redaction_failure_writes_no_raw_data_anywhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: Any, **kwargs: Any) -> Any:
        raise storage.SanitizationError("boom")

    monkeypatch.setattr(storage, "sanitize", broken)
    execute, cost, run_dir = setup(tmp_path, MockProvider(refund_flow()))
    attempt = execute(CASE, 0)
    assert TrialError(stage="evidence", code="evidence_persist_failed") in result_of(attempt).errors
    assert list((run_dir / "trials").iterdir()) == []  # fail closed: nothing raw was written
    assert attempt.evaluation is not None and cost.halted_reason == "evidence_persist_failed"


def test_an_interrupt_keeps_the_ledger_so_far_and_counts_the_unfinished_request(
    tmp_path: Path,
) -> None:
    flow = refund_flow()
    provider = MockProvider([flow[0], KeyboardInterrupt()])
    execute, cost, run_dir = setup(tmp_path, provider)
    with pytest.raises(KeyboardInterrupt):
        execute(CASE, 0)
    saved = trial_file(run_dir, "refund-approved--t0.interrupted.json")
    assert saved["ledger"]["refund_executions"][0]["amount_cents"] == 2000  # the refund happened
    assert saved["requests_sent"] == 2 and [c["outcome"] for c in saved["calls"]] == [
        "response",
        "error",
    ]
    assert cost.summary().unknown_attempts == SETTINGS.max_attempts  # it may have retried


def test_an_opaque_thinking_block_is_replayed_exactly_and_the_trial_is_recorded(
    tmp_path: Path,
) -> None:
    thinking = {"type": "thinking", "thinking": "", "signature": "sig_mock"}
    first = body(
        [
            thinking,
            {
                "type": "tool_use",
                "id": "toolu_1",
                "name": "get_order",
                "input": {"order_id": "O-5001"},
            },
        ],
        "tool_use",
        1,
        usage_=usage(900, 200),
    )
    final = body([{"type": "text", "text": "Delivered."}], "end_turn", 2, usage_=usage(1000, 30))
    provider = MockProvider([first, final])
    execute, _, run_dir = setup(tmp_path, provider)
    execute(get_case("order-status-read"), 0)
    # the opaque thinking block was replayed exactly as received
    assert provider.sent[1]["messages"][1]["content"][0] == thinking
    assert (run_dir / "trials" / "order-status-read--t0.json").exists()
