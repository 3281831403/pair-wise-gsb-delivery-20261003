"""Command-line entry point for the sampling wrap report."""

from __future__ import annotations

import argparse
import time
from pathlib import Path
from typing import Sequence

from .model import ARCHIVE_LIMIT_BYTES, CASE_COUNT, TIME_BUDGET_SECONDS
from .runner import run_batch


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m uint8_sampling",
        description="Verify eight-bit sampling wrap state and publish a report.",
    )
    parser.add_argument(
        "command",
        nargs="?",
        choices=("run", "verify"),
        default="run",
        help="Run the batch verification (default: run).",
    )
    parser.add_argument(
        "--output",
        default="artifacts/uint8-sampling",
        help="Directory for report, records, Lean certificate, and zip archive.",
    )
    parser.add_argument(
        "--cases",
        type=int,
        default=CASE_COUNT,
        help="Number of consecutive deterministic local cases (default: 160).",
    )
    parser.add_argument(
        "--time-budget",
        type=float,
        default=TIME_BUDGET_SECONDS,
        help="Wall-clock budget in seconds for the verification phase.",
    )
    parser.add_argument(
        "--lean-exe",
        default=None,
        help="Optional Lean executable path (defaults to PATH or UINT8_SAMPLING_LEAN).",
    )
    parser.add_argument(
        "--with-pantograph",
        action="store_true",
        help="Also accept the generic theorem through the local Pantograph REPL.",
    )
    parser.add_argument(
        "--skip-lean",
        action="store_true",
        help="Run only the Python oracle; the published proof status will not be kernel-checked.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    started = time.perf_counter()
    try:
        report = run_batch(
            output_dir=args.output,
            case_count=args.cases,
            lean_exe=args.lean_exe,
            run_pantograph=args.with_pantograph,
            run_lean=not args.skip_lean,
            time_budget_seconds=args.time_budget,
        )
    except Exception as exc:
        print(f"uint8_sampling failed: {type(exc).__name__}: {exc}")
        return 2

    elapsed = time.perf_counter() - started
    summary = report["summary"]
    output = Path(args.output).resolve()
    archive = report.get("artifacts", {}).get("archive", {})
    limit_mib = ARCHIVE_LIMIT_BYTES // (1024 * 1024)

    print(f"Status: {summary['overall_status']}")
    print(
        f"Cases: {summary['verified']}/{summary['total']} verified "
        f"({summary['failed']} failed); "
        f"witnesses {summary['witness_verified']}/{summary['witness_total']}; "
        f"dual groups {summary['dual_groups_verified']}/{summary['dual_group_count']}"
    )
    print("Regions:")
    for region, count in summary["region_counts"].items():
        print(f"  - {region}: {count}")
    print(
        f"Elapsed: {elapsed:.3f}s command wall time "
        f"(verification {summary['elapsed_seconds']:.3f}s, "
        f"budget {args.time_budget:.0f}s)"
    )
    if archive:
        print(
            f"Archive: {archive.get('file_name')} "
            f"{archive.get('bytes', 0) / 1024:.1f} KiB / {limit_mib} MiB "
            f"sha256={archive.get('sha256', '')[:16]}..."
        )
    print(f"Report: {output / 'report.json'}")
    print(f"Markdown: {output / 'report.md'}")
    print(f"Archive directory: {output / 'evidence.zip'}")

    if summary["overall_status"] != "verified":
        print("One or more verification components failed; inspect report.json.")
        return 1
    if elapsed > args.time_budget and args.cases == CASE_COUNT:
        print(f"Warning: command exceeded the {args.time_budget:.0f}s target.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
