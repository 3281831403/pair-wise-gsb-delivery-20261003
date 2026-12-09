"""Command-line entry point for quota recovery checks."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Sequence

from .benchmark import run_benchmark
from .core import QuotaKernel


def _print_json(payload: object) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m quota_recovery",
        description="Evaluate natural-number quota recovery with explicit premises.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    evaluate_parser = subparsers.add_parser("evaluate", help="evaluate one quota request")
    evaluate_parser.add_argument("capacity", type=int, help="natural-number capacity")
    evaluate_parser.add_argument("request", type=int, help="natural-number request")
    evaluate_parser.add_argument("--label", help="optional presentation label")

    benchmark_parser = subparsers.add_parser("benchmark", help="run the 200-request check")
    benchmark_parser.add_argument("--count", type=int, default=200)
    benchmark_parser.add_argument(
        "--output-dir",
        default="quota-recovery-output",
        help="directory for JSONL, HTML, and report artifacts",
    )
    benchmark_parser.add_argument(
        "--no-output",
        action="store_true",
        help="run in memory without writing artifacts",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    arguments = parser.parse_args(argv)

    if arguments.command == "evaluate":
        evaluation = QuotaKernel().evaluate(
            arguments.capacity,
            arguments.request,
            label=arguments.label,
        )
        _print_json(evaluation.to_dict())
        return 0 if evaluation.verify() else 2

    report = run_benchmark(
        count=arguments.count,
        output_dir=None if arguments.no_output else arguments.output_dir,
    )
    _print_json(report.to_dict())
    if not report.passed:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
