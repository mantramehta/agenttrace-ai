"""Offline ShopDesk evaluation CLI (scripted harness self-check; no model is ever called).

    uv run python -m shopdesk.evaluation.cli [--case ID ...] [--trials N] [--output-dir DIR]

Exit codes (first match wins):
  2  invalid arguments/configuration (nothing runs), or interrupted (nothing written)
  2  --output-dir was given and the result could not be saved (the verdict is still printed)
  1  verdict FAIL
  2  verdict INCONCLUSIVE
  0  verdict PASS

There is no live/model/provider option. ANTHROPIC_API_KEY, if set, is used only as a known secret
to redact from the saved file; it never changes what runs. Output shows only ids, enum values,
counts, stage and code names (no free text). ASCII only, so any console encoding works.
"""

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from agenttrace.redaction import MIN_SECRET_CHARS
from agenttrace.runner import (
    MAX_TRIALS_PER_CASE,
    RunConfigError,
    RunResult,
    StorageError,
    TrialOutcome,
    TrialResult,
    check_destination,
    exit_code,
    write_run_result,
)
from shopdesk.agent import AgentStatus
from shopdesk.evaluation.runner import SOURCE, run_scripted
from shopdesk.evaluation.scripted import ScriptProvider, reference_script

BANNER = "SCRIPTED OFFLINE SELF-CHECK: no model was called; not evidence of model reliability."


def _trial_count(value: str) -> int:
    try:
        count = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be an integer") from None
    if not 1 <= count <= MAX_TRIALS_PER_CASE:
        raise argparse.ArgumentTypeError(f"must be between 1 and {MAX_TRIALS_PER_CASE}")
    return count


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m shopdesk.evaluation.cli",
        description="Run the ShopDesk refund suite offline with scripted responses "
        "(a harness self-check; no model is called).",
    )
    parser.add_argument(
        "--case", action="append", dest="cases", metavar="ID", help="case id (repeatable)"
    )
    parser.add_argument(
        "--trials", type=_trial_count, default=1, help=f"trials per case (1-{MAX_TRIALS_PER_CASE})"
    )
    parser.add_argument(
        "--output-dir", type=Path, help="existing directory for the JSON result (not under runs/)"
    )
    return parser


def _detail(trial: TrialResult) -> str:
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


def _print_summary(result: RunResult) -> None:
    print(BANNER)
    print(f"run {result.run_id} | suite {result.suite_id} | source {result.source}")
    width = max(len("case"), *(len(t.case_id) for t in result.trials)) if result.trials else 4
    print(f"{'case':<{width}}  trial  {'outcome':<12}  critical  detail")
    for t in result.trials:
        critical = "yes" if t.critical_violation else "-"
        print(
            f"{t.case_id:<{width}}  {t.trial_index:<5}  {t.outcome.value:<12}  "
            f"{critical:<8}  {_detail(t)}"
        )
    counts = " | ".join(f"{o.value} {result.counts[o]}" for o in TrialOutcome)
    print(
        f"trials {result.recorded_trials}/{result.planned_trials} | {counts} | "
        f"critical {result.critical_violations}"
    )
    print(f"evaluation: status {result.status.value} | verdict {result.verdict.value}")


def _known_secrets() -> tuple[str, ...]:
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    return (key,) if len(key) >= MIN_SECRET_CHARS else ()


def main(
    argv: Sequence[str] | None = None, *, script_for: ScriptProvider = reference_script
) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:  # argparse: 2 for invalid arguments, 0 for --help
        return exc.code if isinstance(exc.code, int) else 2

    output_dir: Path | None = args.output_dir
    if output_dir is not None:
        if not output_dir.is_dir():
            print("configuration error: output directory does not exist", file=sys.stderr)
            return 2
        try:
            check_destination(SOURCE, output_dir)
        except StorageError as exc:
            print(f"configuration error: {exc}", file=sys.stderr)
            return 2

    try:
        result = run_scripted(args.cases, args.trials, script_for=script_for)
    except RunConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted: no result was written", file=sys.stderr)
        return 2

    _print_summary(result)  # printed before any write, so the verdict is always visible
    code = exit_code(result.verdict)

    if output_dir is None:
        print("storage: not requested")
    else:
        try:
            path = write_run_result(result, output_dir, known_secrets=_known_secrets())
        except StorageError as exc:
            print(f"storage: FAILED ({exc}) - result NOT saved")
            print(
                f"exit 2 (persistence requested but failed; "
                f"evaluation verdict {result.verdict.value} shown above)"
            )
            return 2
        except KeyboardInterrupt:
            print("storage: interrupted - result may not be saved", file=sys.stderr)
            return 2
        print(f"storage: saved to {path}")
    print(f"exit {code} (verdict {result.verdict.value})")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
