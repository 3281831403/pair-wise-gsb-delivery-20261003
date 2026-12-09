#!/usr/bin/env python
#-------------------------------------------------------------------------------
# scripts/trace_report.py
#
# Build evidence-preserving reports from bounded ELF call-trace JSONL files.
# The static ELF/DWARF query path uses pyelftools and remains available as
# `trace_report.py query`.
#
# This code is in the public domain.
#-------------------------------------------------------------------------------
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from elftools.common.exceptions import ELFError
from elftools.trace_report import (
    MAX_RUN_RECORD_BYTES,
    ImageResolver,
    TraceReportError,
    build_report,
    load_candidates,
    load_trace_paths,
    parse_optional_int,
    render_text,
)


def _add_report_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "records",
        nargs="+",
        help="JSONL/NDJSON run files or directories containing them",
    )
    parser.add_argument(
        "--elf",
        help="ELF image used for symbol/DWARF address resolution",
    )
    parser.add_argument(
        "--candidates",
        help="JSON file with static candidate call sites",
    )
    parser.add_argument(
        "--load-bias",
        default=None,
        help="Runtime load bias for position-independent images (integer or 0x...)",
    )
    parser.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="Report output format (default: text)",
    )
    parser.add_argument(
        "--output",
        "-o",
        help="Write the report to this file instead of standard output",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Return exit code 1 when evidence is incomplete or ambiguous",
    )


def _command_report(args: argparse.Namespace) -> int:
    try:
        runs = load_trace_paths(args.records)
        candidates = load_candidates(args.candidates) if args.candidates else []
        load_bias = parse_optional_int(args.load_bias) if args.load_bias is not None else None
        report = build_report(
            runs,
            elf_path=args.elf,
            candidates=candidates,
            load_bias=load_bias,
        )
        output = report.to_json() if args.format == "json" else render_text(report)
    except (TraceReportError, OSError, json.JSONDecodeError, ELFError) as exc:
        print(f"trace_report: error: {exc}", file=sys.stderr)
        return 2

    try:
        if args.output:
            Path(args.output).write_text(output + "\n", encoding="utf-8")
        else:
            print(output)
    except OSError as exc:
        print(f"trace_report: cannot write report: {exc}", file=sys.stderr)
        return 2

    if args.strict:
        incomplete = any(not run["evidence_complete"] for run in report.runs)
        ambiguous = any(
            call["attribution"]["status"] == "ambiguous"
            for run in report.runs
            for call in run["calls"]
        )
        return 1 if incomplete or ambiguous else 0
    return 0


def _command_query(args: argparse.Namespace) -> int:
    try:
        address = parse_optional_int(args.address)
        if address is None:
            raise TraceReportError("Address is required")
        load_bias = parse_optional_int(args.load_bias) or 0
        with ImageResolver(args.elf) as resolver:
            location = resolver.resolve(address, load_bias=load_bias)
        if args.format == "json":
            print(json.dumps(location.to_dict(), ensure_ascii=False, indent=2))
        else:
            print(f"image: {location.image_path}")
            print(f"address: {location.address:#x}")
            print(f"precision: {location.precision}")
            if location.section:
                print(f"section: {location.section}")
            if location.file_offset is not None:
                print(f"file_offset: {location.file_offset:#x}")
            if location.symbol:
                print(
                    "symbol: "
                    f"{location.symbol} at {location.symbol_address:#x} "
                    f"offset {location.symbol_offset:#x}"
                )
            if location.source_file and location.source_line is not None:
                column = f":{location.source_column}" if location.source_column else ""
                print(f"source: {location.source_file}:{location.source_line}{column}")
            for note in location.notes:
                print(f"note: {note}")
    except (TraceReportError, OSError, ELFError) as exc:
        print(f"trace_report query: error: {exc}", file=sys.stderr)
        return 2
    return 0


def _command_check(args: argparse.Namespace) -> int:
    try:
        runs = load_trace_paths(args.records)
    except (TraceReportError, OSError) as exc:
        print(f"trace_report check: error: {exc}", file=sys.stderr)
        return 2

    ok = True
    for run in runs:
        status = "ok" if run.evidence_complete and run.diagnostic_bytes <= run.max_bytes else "incomplete"
        print(
            f"{run.run_id}: {status} calls={len(run.calls)} "
            f"bytes={run.diagnostic_bytes}/{MAX_RUN_RECORD_BYTES} issues={len(run.issues)}"
        )
        for issue in run.issues:
            ok = False
            line = f" line={issue.line}" if issue.line is not None else ""
            print(f"  {issue.code}{line}: {issue.message}")
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="trace_report.py",
        description="Report proven call order across bounded ELF QEMU replay records.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    report_parser = subparsers.add_parser("report", help="Build a multi-run report")
    _add_report_arguments(report_parser)
    report_parser.set_defaults(handler=_command_report)

    query_parser = subparsers.add_parser("query", help="Resolve one address in an ELF image")
    query_parser.add_argument("--elf", required=True, help="ELF image")
    query_parser.add_argument("address", help="Runtime or image address (integer or 0x...)")
    query_parser.add_argument("--load-bias", default=None, help="Runtime load bias")
    query_parser.add_argument(
        "--format", choices=("text", "json"), default="text", help="Output format"
    )
    query_parser.set_defaults(handler=_command_query)

    check_parser = subparsers.add_parser("check", help="Validate diagnostic record files")
    check_parser.add_argument("records", nargs="+", help="JSONL files or directories")
    check_parser.set_defaults(handler=_command_check)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.handler(args))


if __name__ == "__main__":
    raise SystemExit(main())
