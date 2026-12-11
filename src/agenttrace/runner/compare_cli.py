"""Offline comparison of two saved runs. No network, no API key, nothing written.

    uv run python -m agenttrace.runner.compare_cli A.json B.json [--label-a v1] [--label-b v2]

Exit codes: 2 the runs cannot be compared honestly; 1 a regression was OBSERVED (B has more trials
with proven failures than A in some case); 0 none observed. Exit 0 does not mean B is better.
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from agenttrace.runner.compare import ComparisonError, compare_runs, format_comparison, load_run


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m agenttrace.runner.compare_cli")
    parser.add_argument("result_a", type=Path)
    parser.add_argument("result_b", type=Path)
    parser.add_argument("--label-a", default="A")
    parser.add_argument("--label-b", default="B")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse: 2 for invalid arguments, 0 for --help
        return exc.code if isinstance(exc.code, int) else 2
    try:
        run_a, cost_a = load_run(args.result_a)
        run_b, cost_b = load_run(args.result_b)
        comparison = compare_runs(
            run_a, run_b, label_a=args.label_a, label_b=args.label_b, cost_a=cost_a, cost_b=cost_b
        )
    except ComparisonError as exc:
        print(f"cannot compare: {exc}", file=sys.stderr)
        return 2
    print(format_comparison(comparison))
    return 1 if comparison.regression_observed else 0


if __name__ == "__main__":
    raise SystemExit(main())
