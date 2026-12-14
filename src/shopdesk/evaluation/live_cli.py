"""Live ShopDesk evaluation CLI: the only way to spend money, and only when authorized.

    # Step 1: show the plan. Reads no API key, makes no network call, always exits 2.
    uv run python -m shopdesk.evaluation.live_cli --version src/shopdesk/versions/v1.toml \\
        --case refund-approved --trials 1 --max-cost-usd 0.25

    # Step 2: repeat the same arguments with the code printed in step 1.
    ... --authorize <12 hex characters>

The authorization code is a hash of the exact plan (model, effort, limits, cases, trials, cap,
price table, retry settings, git commit, version hash, non-secret environment overrides) and of
today's UTC date. Change anything, or wait for UTC midnight, and the code no longer matches.
Every guard below runs BEFORE the API key is read. There are no defaults for the version, cases,
trials or cap. The offline CLI (`shopdesk.evaluation.cli`) has no live option and never will.

RAG versions (M2.7, v3) add `--suite shopdesk-rag` (default: the refund suite) and three separate
application budgets inside the one `--max-cost-usd`: the groundedness judge gets exactly one
worst-case judge request per trial, Voyage embeddings get the worst case of embedding the whole
corpus plus every possible search query, and the agent gets the rest (refused if that cannot fit
one agent request). The corpus fingerprint is verified and both price tables are checked before
any key is read; the Voyage key is read only after authorization, like the Anthropic key.

Exit codes: 0 PASS - 1 FAIL - 2 INCONCLUSIVE, refused, not authorized, interrupted, or a result
could not be saved. Output shows ids, enum values, counts and fixed text only (ASCII).
"""

import argparse
import hashlib
import hmac
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from agenttrace.config import ENV_VARS, AnthropicSettings, LLMConfigurationError
from agenttrace.evaluation import CaseSpec, SuiteSpec
from agenttrace.llm.metering import CostMeter, format_cost
from agenttrace.llm.pricing import (
    ModelPrice,
    PriceTable,
    PriceTableError,
    load_price_table,
)
from agenttrace.rag import EmbeddingClient, EmbeddingError, VoyageEmbeddingClient
from agenttrace.rag.budget import (
    EmbeddingMeter,
    EmbeddingPrice,
    EmbeddingPriceError,
    MeteredEmbeddingClient,
    load_embedding_price_table,
)
from agenttrace.rag.voyage import API_KEY_ENV as VOYAGE_KEY_ENV
from agenttrace.runner import (
    MAX_TRIALS_PER_CASE,
    MAX_TRIALS_PER_RUN,
    RunConfigError,
    RunResult,
    StorageError,
    TrialOutcome,
    TrialResult,
    exit_code,
    new_run_id,
    run_suite,
    select_cases,
    write_run_result,
    write_sanitized_json,
)
from agenttrace.tracing.models import utc_now
from shopdesk.agent import AgentStatus
from shopdesk.evaluation.live import (
    MAX_QUERY_BYTES,
    PROVIDER_SOURCE,
    SCRIPTED_SOURCE,
    ClientFactory,
    LiveRag,
    LiveSettings,
    live_source,
    make_live_executor,
)
from shopdesk.evaluation.rag import (
    RagSetupError,
    build_versioned_search,
    verified_chunks,
    version_identity,
)
from shopdesk.evaluation.rag_suite import RAG_SUITE
from shopdesk.evaluation.suite import REFUND_SUITE
from shopdesk.versions import LoadedVersion, RagSection, VersionConfigError, load_version

# A code constant: no flag or environment variable can raise it.
HARD_MAX_COST_USD = Decimal("5.00")
EXPECTED_BASE_URL = "https://api.anthropic.com"
CODE_LENGTH = 12
SCHEMA_VERSION = 1
DEFAULT_RUNS_ROOT = Path("runs") / "live"
DEFAULT_EMBEDDING_CACHE = Path(".cache") / "embeddings"  # gitignored
SUITES = {suite.id: suite for suite in (REFUND_SUITE, RAG_SUITE)}
# (rag section, environment) -> embedding client. Tests only; not reachable from the command line.
EmbeddingFactory = Callable[[RagSection, Mapping[str, str]], EmbeddingClient]
_PLAN_ONLY_KEY = (
    "plan-only-placeholder-not-a-key"  # lets the plan validate env without the real key
)
_NONSECRET_ENV = {field: var for field, var in ENV_VARS.items() if field != "api_key"}
_CODE_RE = re.compile(rf"^[0-9a-f]{{{CODE_LENGTH}}}$")
GitInfo = tuple[str, bool]  # (HEAD sha, working tree has uncommitted or untracked changes)


class Refusal(Exception):
    """A guard refused the run. The message is fixed text; nothing was called."""


# --- the plan --------------------------------------------------------------------------


class LivePlan(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    suite_id: str
    case_ids: tuple[str, ...]
    trials: int
    version: str
    config_sha256: str
    model: str
    effort: str
    max_output_tokens: int
    max_input_tokens: int
    max_llm_turns: int
    max_tool_calls: int
    price_source_url: str
    price_verified_on: str
    rates_usd_per_mtok: dict[str, str]
    long_context_threshold_tokens: int
    max_attempts: int
    cap_usd: str
    worst_case_attempt_usd: str
    reservation_usd: str
    max_requests: int
    worst_case_without_cap_usd: str
    env: dict[str, str | None]
    git_sha: str
    date_utc: str


class RagPlan(BaseModel):
    """The RAG part of a plan (RAG versions only), covered by the same authorization code."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    corpus_sha256: str
    chunks: int
    embedding_provider: str
    embedding_model: str
    embedding_dimensions: int
    top_k: int
    min_score: str
    max_evidence_chars: int
    embedding_price_source_url: str
    embedding_price_verified_on: str
    embedding_usd_per_mtok: str
    judge_model: str
    judge_effort: str
    judge_max_output_tokens: int
    judge_max_input_tokens: int
    judge_max_claims: int
    judging: bool  # the judge runs only for the RAG suite
    judge_rates_usd_per_mtok: dict[str, str]
    judge_reservation_usd: str
    agent_cap_usd: str
    judge_cap_usd: str
    embedding_cap_usd: str


def authorization_code(plan: LivePlan, rag: RagPlan | None = None) -> str:
    payload: dict[str, Any] = plan.model_dump(mode="json")
    if rag is not None:  # M1 plans hash exactly as before
        payload = {"plan": payload, "rag": rag.model_dump(mode="json")}
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:CODE_LENGTH]


def _fmt(value: Decimal) -> str:
    return format(value, "f")


@dataclass(frozen=True)
class Prepared:
    plan: LivePlan
    loaded: LoadedVersion
    price: ModelPrice
    cap: Decimal  # the agent's own cap (the whole cap for a non-RAG version)
    cases: tuple[CaseSpec, ...]
    preview: AnthropicSettings
    suite: SuiteSpec = REFUND_SUITE
    rag: RagPlan | None = None
    judge_price: ModelPrice | None = None
    embedding_price: EmbeddingPrice | None = None


def git_info() -> GitInfo:
    """HEAD and cleanliness of the repository in the current directory."""
    try:
        sha = subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True, timeout=30
        ).stdout.strip()
        status = subprocess.run(
            ["git", "status", "--porcelain"], capture_output=True, text=True, check=True, timeout=30
        ).stdout
    except (OSError, subprocess.SubprocessError):
        raise Refusal("cannot determine the git state (is this a git repository?)") from None
    return sha, bool(status.strip())


def prepare(
    *,
    version_path: Path,
    case_ids: Sequence[str],
    trials: int,
    cap: Decimal,
    environ: Mapping[str, str],
    git: Callable[[], GitInfo],
    now: datetime,
    price_path: Path | None,
    suite_id: str = REFUND_SUITE.id,
    embedding_price_path: Path | None = None,
) -> Prepared:
    """Every guard that can run without the API key, then the plan. Raises `Refusal`."""
    if environ.get("CI") or environ.get("GITHUB_ACTIONS"):
        raise Refusal("live runs are never allowed in CI")
    try:
        loaded = load_version(version_path)
    except VersionConfigError as exc:
        raise Refusal(f"version file: {exc}") from None
    try:
        table: PriceTable = load_price_table(price_path)
        table.check_fresh(now.astimezone(UTC).date())
        price = table.price_for(loaded.config.model)
    except PriceTableError as exc:
        raise Refusal(f"price table: {exc}") from None
    suite = SUITES.get(suite_id)
    if suite is None:
        raise Refusal("unknown suite")
    if suite.id == RAG_SUITE.id and loaded.rag is None:
        raise Refusal("the RAG suite needs a version with [rag] and [judge]")
    try:
        cases = select_cases(suite, list(case_ids))
    except RunConfigError as exc:
        raise Refusal(f"cases: {exc}") from None
    if not 1 <= trials <= MAX_TRIALS_PER_CASE or len(cases) * trials > MAX_TRIALS_PER_RUN:
        raise Refusal("trial count is out of range")
    if not Decimal(0) < cap <= HARD_MAX_COST_USD:
        raise Refusal(f"--max-cost-usd must be above 0 and at most {_fmt(HARD_MAX_COST_USD)}")

    sha, dirty = git()
    if dirty:
        raise Refusal("the working tree has uncommitted changes; commit them first")

    env = {var: (environ.get(var) or None) for var in _NONSECRET_ENV.values()}
    present = {var: value for var, value in env.items() if value is not None}
    try:
        # The real key is not read: a placeholder lets the non-secret settings validate.
        preview = AnthropicSettings.from_env({**present, ENV_VARS["api_key"]: _PLAN_ONLY_KEY})
    except LLMConfigurationError as exc:
        raise Refusal(str(exc)) from None
    if preview.base_url != EXPECTED_BASE_URL:
        raise Refusal("AGENTTRACE_LLM_BASE_URL must be unset or the official API endpoint")
    if loaded.config.max_output_tokens > preview.max_output_tokens_limit:
        raise Refusal("max_output_tokens exceeds the configured max_output_tokens_limit")
    try:
        meter = CostMeter(
            model=loaded.config.model,
            price=price,
            cap_usd=cap,
            input_ceiling_tokens=loaded.max_input_tokens,
            max_output_tokens=loaded.config.max_output_tokens,
            max_attempts=preview.max_attempts,
        )
    except ValueError:
        raise Refusal(
            "input ceiling must be below the model's long-context price threshold"
        ) from None
    rag_plan: RagPlan | None = None
    judge_price: ModelPrice | None = None
    embedding_price: EmbeddingPrice | None = None
    agent_cap = cap
    if loaded.rag is not None and loaded.judge is not None:
        rag_plan, judge_price, embedding_price = _rag_plan(
            loaded,
            table,
            suite,
            len(cases) * trials,
            cap,
            preview,
            now,
            embedding_price_path,
        )
        agent_cap = Decimal(rag_plan.agent_cap_usd)
    if agent_cap < meter.reservation_usd:
        raise Refusal("the cap is below the worst case of a single request; nothing could run")

    max_requests = len(cases) * trials * loaded.config.max_llm_turns
    plan = LivePlan(
        suite_id=suite.id,
        case_ids=tuple(c.id for c in cases),
        trials=trials,
        version=loaded.version,
        config_sha256=loaded.config_sha256,
        model=loaded.config.model,
        effort=str(loaded.config.effort),
        max_output_tokens=loaded.config.max_output_tokens,
        max_input_tokens=loaded.max_input_tokens,
        max_llm_turns=loaded.config.max_llm_turns,
        max_tool_calls=loaded.config.max_tool_calls,
        price_source_url=table.source_url,
        price_verified_on=table.verified_on.isoformat(),
        rates_usd_per_mtok={
            "input": _fmt(price.input_per_mtok),
            "cache_write_5m": _fmt(price.cache_write_5m_per_mtok),
            "cache_write_1h": _fmt(price.cache_write_1h_per_mtok),
            "cache_read": _fmt(price.cache_read_per_mtok),
            "output": _fmt(price.output_per_mtok),
        },
        long_context_threshold_tokens=price.long_context_threshold_tokens,
        max_attempts=preview.max_attempts,
        cap_usd=_fmt(cap),
        worst_case_attempt_usd=_fmt(meter.worst_case_attempt_usd),
        reservation_usd=_fmt(meter.reservation_usd),
        max_requests=max_requests,
        worst_case_without_cap_usd=_fmt(meter.reservation_usd * max_requests),
        env=dict(sorted(env.items())),
        git_sha=sha,
        date_utc=now.astimezone(UTC).date().isoformat(),
    )
    return Prepared(
        plan=plan,
        loaded=loaded,
        price=price,
        cap=agent_cap,
        cases=cases,
        preview=preview,
        suite=suite,
        rag=rag_plan,
        judge_price=judge_price,
        embedding_price=embedding_price,
    )


def _rag_plan(
    loaded: LoadedVersion,
    table: PriceTable,
    suite: SuiteSpec,
    planned_trials: int,
    cap: Decimal,
    preview: AnthropicSettings,
    now: datetime,
    embedding_price_path: Path | None,
) -> tuple[RagPlan, ModelPrice, EmbeddingPrice]:
    """Verify the corpus and prices (no key, no network) and split the cap three ways."""
    rag, judge = loaded.rag, loaded.judge
    assert rag is not None and judge is not None
    try:
        chunks = verified_chunks(rag)
    except RagSetupError as exc:
        raise Refusal(str(exc)) from None
    try:
        judge_price = table.price_for(judge.model)
    except PriceTableError:
        raise Refusal("price table: the judge model is not in the verified price table") from None
    try:
        embedding_table = load_embedding_price_table(embedding_price_path)
        embedding_table.check_fresh(now.astimezone(UTC).date())
        embedding_price = embedding_table.price_for(rag.embedding_model)
    except EmbeddingPriceError as exc:
        raise Refusal(f"embedding price table: {exc}") from None
    if judge.max_output_tokens > preview.max_output_tokens_limit:
        raise Refusal("the judge's max_output_tokens exceeds max_output_tokens_limit")
    judging = suite.id == RAG_SUITE.id
    try:
        judge_meter = CostMeter(
            model=judge.model,
            price=judge_price,
            cap_usd=Decimal(1),  # a placeholder: only the per-request worst case is read here
            input_ceiling_tokens=judge.max_input_tokens,
            max_output_tokens=judge.max_output_tokens,
            max_attempts=preview.max_attempts,
        )
    except ValueError:
        raise Refusal(
            "the judge's input ceiling must be below the long-context threshold"
        ) from None
    judge_cap = judge_meter.reservation_usd * planned_trials if judging else Decimal(0)
    probe = EmbeddingMeter(
        provider=rag.embedding_provider,
        model=rag.embedding_model,
        price=embedding_price,
        cap_usd=Decimal(1),
    )
    queries = planned_trials * loaded.config.max_tool_calls
    embedding_cap = probe.cost_of([c.embedding_text for c in chunks]) + queries * probe.cost_of(
        ["x" * MAX_QUERY_BYTES]
    )
    agent_cap = cap - judge_cap - embedding_cap
    if agent_cap <= 0:
        raise Refusal("the cap cannot cover the judge and embedding budgets")
    plan = RagPlan(
        corpus_sha256=rag.corpus_sha256,
        chunks=len(chunks),
        embedding_provider=rag.embedding_provider,
        embedding_model=rag.embedding_model,
        embedding_dimensions=rag.embedding_dimensions,
        top_k=rag.top_k,
        min_score=str(rag.min_score),
        max_evidence_chars=rag.max_evidence_chars,
        embedding_price_source_url=embedding_table.source_url,
        embedding_price_verified_on=embedding_table.verified_on.isoformat(),
        embedding_usd_per_mtok=_fmt(embedding_price.input_per_mtok),
        judge_model=judge.model,
        judge_effort=judge.effort,
        judge_max_output_tokens=judge.max_output_tokens,
        judge_max_input_tokens=judge.max_input_tokens,
        judge_max_claims=judge.max_claims,
        judging=judging,
        judge_rates_usd_per_mtok={
            "input": _fmt(judge_price.input_per_mtok),
            "output": _fmt(judge_price.output_per_mtok),
        },
        judge_reservation_usd=_fmt(judge_meter.reservation_usd),
        agent_cap_usd=_fmt(agent_cap),
        judge_cap_usd=_fmt(judge_cap),
        embedding_cap_usd=_fmt(embedding_cap),
    )
    return plan, judge_price, embedding_price


def print_rag_plan(rag: RagPlan) -> None:
    print(
        f"rag              corpus {rag.corpus_sha256[:16]} ({rag.chunks} chunks) | embeddings "
        f"{rag.embedding_provider}/{rag.embedding_model} ({rag.embedding_dimensions} dims, "
        f"${rag.embedding_usd_per_mtok}/MTok, verified {rag.embedding_price_verified_on})"
    )
    print(
        f"retrieval        top_k {rag.top_k} | min_score {rag.min_score} | evidence budget "
        f"{rag.max_evidence_chars} chars"
    )
    judge = (
        f"{rag.judge_model} (effort {rag.judge_effort}), up to {rag.judge_max_claims} claims, "
        f"worst case per request ${rag.judge_reservation_usd}"
        if rag.judging
        else "not run (the judge runs only for the RAG suite)"
    )
    print(f"judge            {judge}")
    print(
        f"budget split     agent ${rag.agent_cap_usd} | judge ${rag.judge_cap_usd} | embeddings "
        f"${rag.embedding_cap_usd} (upper bound from UTF-8 bytes; whole corpus + every query)"
    )


def print_plan(plan: LivePlan, code: str) -> None:
    rates = " | ".join(f"{k} {v}" for k, v in plan.rates_usd_per_mtok.items())
    print("LIVE RUN PLAN (a paid provider run; nothing has been called yet)")
    print(f"model            {plan.model} (effort {plan.effort}), version {plan.version}")
    print(
        f"limits           output {plan.max_output_tokens} tok/request | input ceiling "
        f"{plan.max_input_tokens} tok/request | {plan.max_llm_turns} LLM turns | "
        f"{plan.max_tool_calls} tool calls per trial"
    )
    print(
        f"work             {len(plan.case_ids)} case(s) x {plan.trials} trial(s): "
        f"{', '.join(plan.case_ids)}"
    )
    print(f"prices (USD/MTok) {rates}")
    print(f"price source     {plan.price_source_url} (verified {plan.price_verified_on})")
    print(f"retries          up to {plan.max_attempts} attempts per request")
    print(
        f"budget           cap ${plan.cap_usd} | worst case per request ${plan.reservation_usd} "
        f"({plan.max_attempts} attempts at the input ceiling and output limit)"
    )
    print(
        f"                 up to {plan.max_requests} requests; "
        f"worst case without the cap ${plan.worst_case_without_cap_usd}"
    )
    print("                 the cap is an application budget, not a provider billing guarantee")
    print(f"commit           {plan.git_sha} | config sha256 {plan.config_sha256[:16]}")
    overrides = {k: v for k, v in plan.env.items() if v is not None}
    print(f"env overrides    {overrides or 'none'}")
    print(f"authorization    {code} (valid for UTC date {plan.date_utc} and exactly this plan)")


# --- output ----------------------------------------------------------------------------


def _trial_detail(trial: TrialResult) -> str:
    parts: list[str] = []
    evaluation = trial.evaluation
    if evaluation is not None:
        if evaluation.failed_ids:
            parts.append("failed: " + ",".join(evaluation.failed_ids))
        if evaluation.error_ids:
            parts.append("evaluator_error: " + ",".join(evaluation.error_ids))
        if evaluation.insufficient_ids:
            parts.append("insufficient: " + ",".join(evaluation.insufficient_ids))
        execution = evaluation.execution
        if not execution.complete:
            parts.append(f"agent: infrastructure_failure ({execution.infrastructure_failure})")
        elif execution.agent_status != AgentStatus.COMPLETED.value:
            parts.append(f"agent: {execution.agent_status}")
    parts.extend(f"{e.stage}: {e.code}" for e in trial.errors)
    return "; ".join(parts) or "-"


def print_summary(result: RunResult, banner: str) -> None:
    print(banner)
    print(f"run {result.run_id} | suite {result.suite_id} | source {result.source}")
    width = max([len("case"), *(len(t.case_id) for t in result.trials)])
    print(f"{'case':<{width}}  trial  {'outcome':<12}  critical  detail")
    for t in result.trials:
        critical = "yes" if t.critical_violation else "-"
        print(
            f"{t.case_id:<{width}}  {t.trial_index:<5}  {t.outcome.value:<12}  "
            f"{critical:<8}  {_trial_detail(t)}"
        )
    counts = " | ".join(f"{o.value} {result.counts[o]}" for o in TrialOutcome)
    print(
        f"trials {result.recorded_trials}/{result.planned_trials} | {counts} | "
        f"critical {result.critical_violations}"
    )
    print(f"evaluation: status {result.status.value} | verdict {result.verdict.value}")


# --- arguments -------------------------------------------------------------------------


def _trial_count(value: str) -> int:
    try:
        count = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be an integer") from None
    if not 1 <= count <= MAX_TRIALS_PER_CASE:
        raise argparse.ArgumentTypeError(f"must be between 1 and {MAX_TRIALS_PER_CASE}")
    return count


def _money(value: str) -> Decimal:
    try:
        amount = Decimal(value)
    except InvalidOperation:
        raise argparse.ArgumentTypeError("must be a decimal number, e.g. 0.25") from None
    if not amount.is_finite() or amount <= 0:
        raise argparse.ArgumentTypeError("must be a positive, finite amount")
    return amount


def _code(value: str) -> str:
    if not _CODE_RE.fullmatch(value):
        raise argparse.ArgumentTypeError(f"must be {CODE_LENGTH} lowercase hex characters")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m shopdesk.evaluation.live_cli",
        description="PAID live provider run of the ShopDesk refund suite. Without --authorize it "
        "only prints the plan and an authorization code (no key read, no network, exit 2).",
    )
    parser.add_argument("--version", type=Path, required=True, metavar="FILE", help="version .toml")
    parser.add_argument(
        "--case", action="append", dest="cases", required=True, metavar="ID", help="case id"
    )
    parser.add_argument("--trials", type=_trial_count, required=True, help="trials per case")
    parser.add_argument(
        "--max-cost-usd",
        type=_money,
        required=True,
        help=f"application budget in USD (at most {HARD_MAX_COST_USD})",
    )
    parser.add_argument(
        "--suite",
        choices=sorted(SUITES),
        default=REFUND_SUITE.id,
        help=f"suite to run (default {REFUND_SUITE.id}; {RAG_SUITE.id} needs a RAG version)",
    )
    parser.add_argument("--authorize", type=_code, help="the code printed by the plan step")
    return parser


# --- the run ---------------------------------------------------------------------------


def _manifest_payload(
    plan: LivePlan,
    code: str,
    run_id: str,
    source: str,
    started_at: datetime,
    rag: RagPlan | None = None,
) -> dict[str, Any]:
    extra = {} if rag is None else {"rag_plan": rag.model_dump(mode="json")}
    return {
        **extra,
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "source": source,
        "authorization_code": code,
        "started_at": started_at.isoformat(),
        "plan": plan.model_dump(mode="json"),
        "note": "A manifest without a result file means the run was interrupted or crashed.",
    }


def _cleanup_empty(run_dir: Path) -> None:
    for directory in (run_dir / "trials", run_dir):
        try:
            directory.rmdir()
        except OSError:
            pass


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    git: Callable[[], GitInfo] = git_info,
    clock: Callable[[], datetime] = utc_now,
    runs_root: Path = DEFAULT_RUNS_ROOT,
    client_factory: ClientFactory
    | None = None,  # tests only; there is no way to pass it on the CLI
    price_path: Path | None = None,
    embedding_factory: EmbeddingFactory | None = None,  # tests only
    embedding_price_path: Path | None = None,
    embedding_cache: Path = DEFAULT_EMBEDDING_CACHE,
) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:  # argparse: 2 for invalid arguments, 0 for --help
        return exc.code if isinstance(exc.code, int) else 2
    env: Mapping[str, str] = os.environ if environ is None else environ

    # -- guards and plan: nothing below reads the API key or touches the network ---------
    now = clock()
    try:
        prepared = prepare(
            version_path=args.version,
            case_ids=args.cases,
            trials=args.trials,
            cap=args.max_cost_usd,
            environ=env,
            git=git,
            now=now,
            price_path=price_path,
            suite_id=args.suite,
            embedding_price_path=embedding_price_path,
        )
    except Refusal as exc:
        print(f"refused: {exc}; nothing was called", file=sys.stderr)
        return 2
    plan = prepared.plan
    code = authorization_code(plan, prepared.rag)
    print_plan(plan, code)
    if prepared.rag is not None:
        print_rag_plan(prepared.rag)
    if args.authorize is None:
        print("NOT AUTHORIZED: this was a plan only. No key was read and nothing was called.")
        print(f"To run exactly this plan, repeat the command with: --authorize {code}")
        return 2
    if not hmac.compare_digest(args.authorize, code):
        print("NOT AUTHORIZED: the code does not match this plan and today's UTC date.")
        print("Nothing was called. Review the plan above and use the code printed with it.")
        return 2

    # -- authorized: only now is the key read --------------------------------------------
    try:
        settings = AnthropicSettings.from_env(env)
    except LLMConfigurationError as exc:
        print(f"refused: {exc}; nothing was called", file=sys.stderr)
        return 2
    if settings.model_dump(exclude={"api_key"}) != prepared.preview.model_dump(exclude={"api_key"}):
        print("refused: environment changed after the plan; nothing was called", file=sys.stderr)
        return 2

    source = live_source(client_factory)
    if embedding_factory is not None:
        source = SCRIPTED_SOURCE  # injected embeddings: never a provider run
        if embedding_cache == DEFAULT_EMBEDDING_CACHE:
            print("refused: injected embeddings need their own cache directory", file=sys.stderr)
            return 2
    voyage_key = env.get(VOYAGE_KEY_ENV, "").strip() if prepared.rag is not None else ""
    started_at = clock()
    run_id = new_run_id(started_at)
    run_dir = runs_root / run_id
    secrets: tuple[str | Any, ...] = (settings.api_key, *((voyage_key,) if voyage_key else ()))
    try:
        (run_dir / "trials").mkdir(parents=True, exist_ok=False)
        write_sanitized_json(
            _manifest_payload(plan, code, run_id, source, started_at, prepared.rag),
            run_dir / "manifest.json",
            known_secrets=secrets,
        )
    except (OSError, StorageError):
        _cleanup_empty(run_dir)
        print("refused: the run manifest could not be written; nothing was called", file=sys.stderr)
        return 2

    meter = CostMeter(
        model=plan.model,
        price=prepared.price,
        cap_usd=prepared.cap,
        input_ceiling_tokens=prepared.loaded.max_input_tokens,
        max_output_tokens=prepared.loaded.config.max_output_tokens,
        max_attempts=settings.max_attempts,
    )
    live_rag: LiveRag | None = None
    if prepared.rag is not None:
        live_rag = _build_live_rag(
            prepared, settings, env, embedding_factory, embedding_cache, run_dir, secrets
        )
        if live_rag is None:
            return 2
    try:
        execute = make_live_executor(
            loaded=prepared.loaded,
            settings=settings,
            meter=meter,
            live=LiveSettings(run_id=run_id, run_dir=run_dir, known_secrets=secrets),
            client_factory=client_factory,
            suite=prepared.suite,
            rag=live_rag,
            source=source,
        )
    except Exception as exc:  # e.g. a non-provider source under runs/: refused before any call
        print(f"refused: {type(exc).__name__}; nothing was called", file=sys.stderr)
        return 2

    notice = (
        f"Live provider run of {plan.model} against the real API. Describes this configuration "
        f"on this date only; {plan.trials} trial(s) per case is a smoke test, not a reliability "
        "measurement."
        if source == PROVIDER_SOURCE
        else "Test run with an injected client; not a provider run."
    )
    collected: list[TrialResult] = []
    problem: str | None = None
    result: RunResult | None = None
    try:
        result = run_suite(
            prepared.suite,
            case_ids=list(plan.case_ids),
            trials=plan.trials,
            execute=execute,
            source=source,
            notice=notice,
            run_id=run_id,
            clock=clock,
            on_trial=collected.append,
        )
    except KeyboardInterrupt:
        problem = "interrupted"
    except Exception as exc:  # a checkpoint or runner failure: keep what exists
        problem = f"aborted ({type(exc).__name__})"
    if result is None:
        trials = collected
        withheld = ""
        if len(trials) == len(plan.case_ids) * plan.trials:
            # Every trial finished but the run still aborted: a complete result could read as PASS.
            # Withhold the last trial (its evidence stays in trials/) so the result is incomplete.
            last, trials = trials[-1], trials[:-1]
            flag = ", CRITICAL VIOLATION" if last.critical_violation else ""
            done = f"{last.case_id}#{last.trial_index} ({last.outcome.value}{flag})"
            withheld = f" Last trial {done} withheld; see trials/."
        result = RunResult.build(
            run_id=run_id,
            suite_id=plan.suite_id,
            source=source,
            notice=f"ABORTED ({problem}).{withheld} {notice}",
            case_ids=list(plan.case_ids),
            trials_per_case=plan.trials,
            trials=trials,
            started_at=started_at,
            finished_at=max(clock(), started_at),
        )

    banner = (
        f"LIVE PROVIDER RUN: {plan.model} (paid)"
        if source == PROVIDER_SOURCE
        else "TEST RUN with an injected client (not a provider run)"
    )
    cost = meter.summary()
    print_summary(result, banner)  # printed before any write, so the verdict is always visible
    print(format_cost(cost))
    print(
        f"budget: cap ${plan.cap_usd} | upper bound ${_fmt(cost.upper_bound_usd)} | "
        f"halted: {cost.halted_reason or '-'}"
    )
    if live_rag is not None:
        judge_cost = live_rag.judge_meter.summary()
        embedding_cost = live_rag.embedding_meter.summary()
        print(
            f"judge: upper bound ${_fmt(judge_cost.upper_bound_usd)} | halted: "
            f"{judge_cost.halted_reason or '-'} | embeddings: upper bound "
            f"${_fmt(embedding_cost.upper_bound_usd)} ({embedding_cost.requests_sent} sent, "
            f"{embedding_cost.requests_refused} refused) | halted: "
            f"{embedding_cost.halted_reason or '-'}"
        )
        total = cost.upper_bound_usd + judge_cost.upper_bound_usd + embedding_cost.upper_bound_usd
        print(f"total upper bound ${_fmt(total)} (agent + judge + embeddings)")
    if problem is not None:
        print(f"run {problem}: the result below is INCOMPLETE")

    code_out = exit_code(result.verdict)
    saved_ok = True
    try:
        write_sanitized_json(cost, run_dir / "cost.json", known_secrets=secrets)
        print(f"cost record: saved to {run_dir / 'cost.json'}")
    except StorageError as exc:
        saved_ok = False
        print(f"cost record: FAILED ({exc})")
    if live_rag is not None:
        for name, record in (
            ("judge_cost.json", live_rag.judge_meter.summary()),
            ("embedding_cost.json", live_rag.embedding_meter.summary()),
        ):
            try:
                write_sanitized_json(record, run_dir / name, known_secrets=secrets)
            except StorageError as exc:
                saved_ok = False
                print(f"{name}: FAILED ({exc})")
    try:
        path = write_run_result(result, run_dir, known_secrets=secrets)
        print(f"storage: saved to {path}")
    except StorageError as exc:
        saved_ok = False
        print(f"storage: FAILED ({exc}) - result NOT saved")
    except KeyboardInterrupt:
        saved_ok = False
        print("storage: interrupted - result may not be saved")
    if problem is not None or not saved_ok:
        print(f"exit 2 (verdict {result.verdict.value}; run problem or storage failure above)")
        return 2
    print(f"exit {code_out} (verdict {result.verdict.value})")
    return code_out


def _build_live_rag(
    prepared: Prepared,
    settings: AnthropicSettings,
    env: Mapping[str, str],
    embedding_factory: EmbeddingFactory | None,
    embedding_cache: Path,
    run_dir: Path,
    secrets: tuple[Any, ...],
) -> LiveRag | None:
    """Build the metered embedding client and the index (this may spend on uncached chunks).

    Returns None after printing why, with the embedding spend so far saved next to the manifest.
    """
    rag, judge, plan = prepared.loaded.rag, prepared.loaded.judge, prepared.rag
    assert rag is not None and judge is not None and plan is not None
    assert prepared.judge_price is not None and prepared.embedding_price is not None
    embedding_meter = EmbeddingMeter(
        provider=rag.embedding_provider,
        model=rag.embedding_model,
        price=prepared.embedding_price,
        cap_usd=Decimal(plan.embedding_cap_usd),
    )
    judge_meter = CostMeter(
        model=judge.model,
        price=prepared.judge_price,
        # A run whose judge budget is 0 never calls the judge; the meter still needs a positive cap.
        cap_usd=Decimal(plan.judge_cap_usd) if plan.judging else Decimal("0.000001"),
        input_ceiling_tokens=judge.max_input_tokens,
        max_output_tokens=judge.max_output_tokens,
        max_attempts=settings.max_attempts,
    )
    try:
        if embedding_factory is not None:
            inner = embedding_factory(rag, env)
        else:
            inner = VoyageEmbeddingClient.from_env(
                model_id=rag.embedding_model, dimensions=rag.embedding_dimensions, environ=env
            )
            if getattr(inner, "origin", None) != "provider":  # a real run never uses anything else
                raise RagSetupError("the embedding client is not a real provider client")
        client = MeteredEmbeddingClient(inner, embedding_meter)
        search = build_versioned_search(
            rag, client, embedding_cache, expected=version_identity(rag)
        )
    except (RagSetupError, EmbeddingError, ValueError) as exc:
        print(f"refused: RAG setup failed ({type(exc).__name__}); see below", file=sys.stderr)
        print(f"embedding spend so far: upper bound ${_fmt(embedding_meter.committed_usd)}")
        with_note = embedding_meter.summary()
        try:
            write_sanitized_json(with_note, run_dir / "embedding_cost.json", known_secrets=secrets)
        except StorageError:
            print("embedding_cost.json: FAILED")
        return None
    return LiveRag(policy_search=search, embedding_meter=embedding_meter, judge_meter=judge_meter)


if __name__ == "__main__":
    raise SystemExit(main())
