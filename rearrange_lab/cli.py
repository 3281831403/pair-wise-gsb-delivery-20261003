"""Command line interface for the rearrangement lab."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .batch import DEFAULT_OUTPUT, run_batch
from .consumer import consume_registry
from .deepcheck import run_deep_check
from .lean_bridge import REPO_ROOT, compile_lean_file
from .oracle import diagnose_set_only


def _parse_int_list(value: str) -> list[int]:
    return [int(part.strip()) for part in value.split(",") if part.strip()]


def _print_summary(summary: dict) -> None:
    counts = summary["counts"]
    timings = summary["timing_s"]
    print("=== Rearrangement batch ===")
    print(
        f"groups={summary['batch_size']} "
        f"normal={counts['normal']} rejected={counts['rejected']} "
        f"failures={counts['failures']} "
        f"set_only_incomplete={counts['set_only_incomplete']}"
    )
    print(
        f"total={timings.get('total_s')}s "
        f"(limit {summary['time_limit_s']}s, "
        f"within={summary['within_time_limit']})"
    )
    for key in (
        "repl_startup_s",
        "dataset_render_s",
        "pantograph_verification_s",
        "frontend_process_s",
        "lean_cli_check_s",
        "archive_s",
    ):
        if key in timings:
            print(f"  {key}: {timings[key]}s")
    archive = summary.get("archive") or {}
    if archive:
        print(
            f"evidence.zip: {archive.get('archive_bytes_with_manifest')} bytes "
            f"(limit {summary['evidence_limit_bytes']}, "
            f"within={archive.get('within_limit')})"
        )
    frontend = summary.get("frontend_check") or {}
    if frontend:
        print(
            f"frontend.process: units={frontend.get('unit_count')} "
            f"errors={frontend.get('error_count')}"
        )
    lean_check = summary.get("lean_cli_check")
    if lean_check:
        print(f"lean CLI check: ok={lean_check.get('ok')}")
    print(f"output directory: {summary['output_dir']}")


def _cmd_batch(args: argparse.Namespace) -> int:
    summary = run_batch(
        output_dir=args.output,
        size=args.size,
        seed=args.seed,
        inject_fail=args.inject_fail,
        run_frontend_check=args.frontend_check,
        run_lean_cli_check=args.lean_check,
        verify_point_goals=args.verify_point_goals,
        build_archive=not args.no_archive,
    )
    _print_summary(summary)
    if summary["counts"]["verified_relations"] == 0:
        return 2
    return 0


def _cmd_consume(args: argparse.Namespace) -> int:
    targets = _parse_int_list(args.targets) if args.targets else [7]
    registry = Path(args.registry)
    output_path = args.out or (registry.parent / "consumer_checks.json")
    report = consume_registry(
        registry_path=registry,
        targets=targets,
        group_ids=args.group or None,
        output_path=output_path,
    )
    print("=== New-session consumer check ===")
    print(
        f"registry={report['registry']} targets={report['targets']} "
        f"checked={report['check_verified']}/{report['check_total']} "
        f"all_verified={report['all_verified']}"
    )
    for check in report["checks"][:20]:
        print(
            f"  {check['group_id']} target={check['target']} "
            f"verified={check['verified']} :: {check['proposition']}"
        )
    if len(report["checks"]) > 20:
        print(f"  ... {len(report['checks']) - 20} more checks")
    print(f"report written: {output_path}")
    return 0 if report["all_verified"] else 1


def _cmd_set_only(args: argparse.Namespace) -> int:
    left = _parse_int_list(args.a)
    right = _parse_int_list(args.b)
    diagnosis = diagnose_set_only(left, right)
    print(json.dumps(diagnosis.to_dict(), ensure_ascii=False, indent=2))
    return 0


def _cmd_lean_check(args: argparse.Namespace) -> int:
    targets = [Path(REPO_ROOT / "lean" / "RearrangeGuarantee.lean")]
    batch_file = Path(args.batch_file) if args.batch_file else (
        Path(args.output) / "GeneratedBatch.lean"
    )
    targets.append(batch_file)
    ok_all = True
    for target in targets:
        ok, output = compile_lean_file(target)
        ok_all = ok_all and ok
        print(f"--- lean {target}: {'OK' if ok else 'FAILED'}")
        if output.strip():
            print(output[-4000:])
    return 0 if ok_all else 1


def _cmd_deep_check(args: argparse.Namespace) -> int:
    report = run_deep_check(args.output)
    lean = report.get("lean_cli", {})
    for name, result in lean.items():
        print(f"lean CLI {name}: ok={result.get('ok')}")
    frontend = report.get("pantograph_frontend") or {}
    if "error_count" in frontend:
        print(
            f"pantograph frontend: units={frontend['unit_count']} "
            f"errors={frontend['error_count']}"
        )
        for error in frontend.get("errors", [])[:10]:
            print("  ", error.get("message"))
    else:
        print(f"pantograph frontend: {frontend}")
    print(f"deep verification ok={report['ok']} elapsed={report['elapsed_s']}s")
    print(f"report: {Path(args.output) / 'deep_verification.json'}")
    return 0 if report["ok"] else 1


def _cmd_rearchive(args: argparse.Namespace) -> int:
    from .archive import build_evidence_archive

    manifest = build_evidence_archive(args.output)
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0 if manifest["within_limit"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rearrange_lab",
        description="Multiplicity-aware pure rearrangement verification lab",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    batch = sub.add_parser("batch", help="run the local 200-group batch")
    batch.add_argument("--output", default=str(DEFAULT_OUTPUT), help="output directory")
    batch.add_argument("--size", type=int, default=200, help="number of groups")
    batch.add_argument("--seed", type=int, default=20261210)
    batch.add_argument(
        "--inject-fail", default=None,
        help="fault-injection hook: mark this group_id as unable to complete",
    )
    batch.add_argument("--frontend-check", action="store_true",
                       help="also compile GeneratedBatch.lean via Pantograph frontend.process "
                            "(heavy; off by default to stay inside the 12s batch budget)")
    batch.add_argument("--lean-check", action="store_true",
                       help="also compile Lean files in fresh lean processes")
    batch.add_argument("--verify-point-goals", action="store_true",
                       help="also issue live Pantograph goals for every probe point "
                            "(slower; the default path uses the oracle plus named Lean decls)")
    batch.add_argument("--no-archive", action="store_true",
                       help="do not build evidence.zip")
    batch.set_defaults(func=_cmd_batch)

    consume = sub.add_parser("consume", help="new-session arbitrary-target consumer")
    consume.add_argument("--registry", default=str(DEFAULT_OUTPUT / "verified_relations.json"))
    consume.add_argument("--targets", default="7",
                         help="comma-separated target values, e.g. 2,5,7,99")
    consume.add_argument("--group", action="append", default=[],
                         help="restrict to a group_id (repeatable)")
    consume.add_argument("--out", default=None, help="JSON report path")
    consume.set_defaults(func=_cmd_consume)

    setonly = sub.add_parser("set-only", help="diagnose value-set-only input")
    setonly.add_argument("--a", default="2,5")
    setonly.add_argument("--b", default="2,5,5")
    setonly.set_defaults(func=_cmd_set_only)

    leancheck = sub.add_parser("lean-check", help="fresh lean compilation checks")
    leancheck.add_argument("--output", default=str(DEFAULT_OUTPUT))
    leancheck.add_argument("--batch-file", default=None)
    leancheck.set_defaults(func=_cmd_lean_check)

    deep = sub.add_parser(
        "deep-check",
        help="full fresh-lean + Pantograph frontend verification of artifacts",
    )
    deep.add_argument("--output", default=str(DEFAULT_OUTPUT))
    deep.set_defaults(func=_cmd_deep_check)

    rearchive = sub.add_parser(
        "rearchive", help="rebuild evidence.zip from the output directory"
    )
    rearchive.add_argument("--output", default=str(DEFAULT_OUTPUT))
    rearchive.set_defaults(func=_cmd_rearchive)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
