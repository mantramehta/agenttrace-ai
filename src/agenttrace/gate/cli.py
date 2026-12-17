"""Offline CI regression gate: an approved baseline run against a candidate run.

    uv run python -m agenttrace.gate.cli digest <run_dir>

    uv run python -m agenttrace.gate.cli check \\
        --baseline <run_dir> --baseline-sha256 <64 hex, from `digest` when it was approved> \\
        --candidate <run_dir> \\
        --expect-config-sha256 <64 hex> --expect-git-sha <commit> \\
        [--judge-failures review|block] [--report-json <new file>]

Both arguments are saved run directories (manifest, result, cost, trials). Nothing is called,
written (except the optional new report file), imported or deleted; no network, no database, no
API key. Every expectation is required: there is no unverified mode.

Exit codes: 0 PASS - 1 REGRESSION - 2 INCONCLUSIVE - 3 ERROR (invalid arguments, missing or
invalid evidence, a failed trust or comparability check, or a report that could not be written).
Only 0 lets CI continue; see the report's `reasons` for why.

The gate checks consistency and RECORDED identities. It does not authenticate provider responses
and cannot prove that the agent ran at the recorded commit (the report says so too).
"""

import argparse
import re
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import NoReturn, TextIO

from agenttrace.gate.evidence import tree_digest
from agenttrace.gate.policy import run_gate
from agenttrace.gate.report import (
    EXIT_CODES,
    Decision,
    Expectations,
    GateReport,
    Policy,
    build_report,
    format_summary,
    reason,
    to_json,
)
from agenttrace.runner.storage import atomic_write_text

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_GIT_SHA = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        print(f"ERROR USAGE_ERROR: {message}", file=sys.stderr)
        raise SystemExit(EXIT_CODES[Decision.ERROR])


def _pattern(regex: re.Pattern[str], what: str) -> Callable[[str], str]:
    def check(value: str) -> str:
        if not regex.fullmatch(value):
            raise argparse.ArgumentTypeError(f"must be {what} (lowercase hex)")
        return value

    return check


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="python -m agenttrace.gate.cli",
        description="Offline agent-regression gate over saved run directories (no provider calls).",
    )
    sub = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
    digest = sub.add_parser("digest", help="print a run directory's tree digest")
    digest.add_argument("run_dir", type=Path)
    check = sub.add_parser("check", help="gate a candidate run against an approved baseline")
    check.add_argument("--baseline", type=Path, required=True)
    check.add_argument(
        "--baseline-sha256", required=True, type=_pattern(_SHA256, "a SHA-256 digest")
    )
    check.add_argument("--candidate", type=Path, required=True)
    check.add_argument(
        "--expect-config-sha256", required=True, type=_pattern(_SHA256, "a SHA-256 digest")
    )
    check.add_argument("--expect-git-sha", required=True, type=_pattern(_GIT_SHA, "a commit id"))
    check.add_argument("--judge-failures", choices=("review", "block"), default="review")
    check.add_argument("--report-json", type=Path, help="write the JSON report to this NEW file")
    return parser


def _write(report: GateReport, path: Path) -> GateReport:
    """Write the report; on failure, the result is an ERROR report (never a silent success)."""
    problem = None
    if path.exists():
        problem = "refusing to overwrite an existing file"
    elif not path.parent.is_dir():
        problem = "the report's directory does not exist"
    else:
        try:
            atomic_write_text(path, to_json(report))
        except OSError as exc:
            problem = f"write failed: {type(exc).__name__}"
    if problem is None:
        return report
    return build_report(
        policy=report.policy,
        expectations=report.expectations,
        reasons=[*report.reasons, reason("REPORT_WRITE_FAILED", "ERROR", detail=problem)],
        checks=list(report.provenance_checks),
        baseline=report.baseline,
        candidate=report.candidate,
        cases=report.cases,
        comparison=report.comparison,
    )


def main(
    argv: Sequence[str] | None = None, *, out: TextIO | None = None, err: TextIO | None = None
) -> int:
    out, err = out or sys.stdout, err or sys.stderr
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:  # usage errors exit 3 (see _Parser); --help exits 0
        return exc.code if isinstance(exc.code, int) else EXIT_CODES[Decision.ERROR]

    if args.command == "digest":
        if not args.run_dir.is_dir():
            print("ERROR INPUT_NOT_FOUND: run directory not found", file=err)
            return EXIT_CODES[Decision.ERROR]
        try:
            print(tree_digest(args.run_dir)[0], file=out)
        except OSError:
            print("ERROR ARTIFACT_INVALID: unreadable file in the run directory", file=err)
            return EXIT_CODES[Decision.ERROR]
        return 0

    policy = Policy(judge_failures=args.judge_failures)
    expectations = Expectations(
        baseline_tree_sha256=args.baseline_sha256,
        candidate_config_sha256=args.expect_config_sha256,
        candidate_git_sha=args.expect_git_sha,
    )
    try:
        report = run_gate(
            baseline_dir=args.baseline,
            candidate_dir=args.candidate,
            expectations=expectations,
            policy=policy,
        )
    except Exception as exc:  # a gate bug must fail closed, never pass
        report = build_report(
            policy=policy,
            expectations=expectations,
            reasons=[reason("INTERNAL_ERROR", "ERROR", detail=f"unexpected {type(exc).__name__}")],
        )
    if args.report_json is not None:
        report = _write(report, args.report_json)
    print(format_summary(report), file=out)
    return report.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
