#-------------------------------------------------------------------------------
# ifunc_diag/cli.py
#
# Command line entry point for maintainers. Four subcommands cover the full
# local workflow:
#
#   collect   - drive GDB (local or QEMU gdbserver) and write a JSONL trace
#   analyze   - turn one trace (+ optional ELF static evidence) into a record
#   compare   - compare two records and report which implementation each run hit
#   batch     - audit many records one at a time; each record is loaded and
#               discarded so a whole corpus of process images is never resident
#
# Eli Bendersky (eliben@gmail.com)
# This code is in the public domain
#-------------------------------------------------------------------------------
from __future__ import annotations

import argparse
import json
from typing import Optional, Sequence

from .compare import compare_runs
from .gdb_backend import CollectionConfig, run_gdb
from .ingest import ELFSymbolProvider, load_run_record, load_trace
from .model import RunRecord
from .report import render_comparison_report, render_run_report


def _read_lines(path: str) -> list[str]:
    with open(path, 'r', encoding='utf-8') as handle:
        return handle.readlines()


def _write_record(record: RunRecord, path: str) -> None:
    with open(path, 'w', encoding='utf-8') as handle:
        json.dump(record.to_dict(), handle, indent=2, sort_keys=True)
        handle.write('\n')


def _analyze(trace_path: str, use_static: bool) -> RunRecord:
    provider = ELFSymbolProvider() if use_static else None
    try:
        record = load_trace(_read_lines(trace_path), provider)
    finally:
        if provider is not None:
            provider.close()
    return record


def cmd_collect(args: argparse.Namespace) -> int:
    config = CollectionConfig(
        run_id=args.run_id,
        target=args.target,
        symbols=args.symbol,
        ifunc_symbols=args.ifunc_symbol or [],
        cpu_label=args.cpu_label,
        argv=args.target_args,
        gdb_executable=args.gdb,
        remote=args.remote,
    )
    run_gdb(config, args.trace_out)
    print(f'wrote trace {args.trace_out}')
    return 0


def cmd_analyze(args: argparse.Namespace) -> int:
    record = _analyze(args.trace, not args.no_static)
    if args.record_out:
        _write_record(record, args.record_out)
        print(f'wrote record {args.record_out}')
    print(render_run_report(record))
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    first = load_run_record(args.run_a)
    second = load_run_record(args.run_b)
    comparison = compare_runs(first, second)
    if args.json_out:
        payload = {
            'overall': comparison.overall_verdict.value,
            'symbols': [item.to_dict() for item in comparison.symbols],
        }
        with open(args.json_out, 'w', encoding='utf-8') as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write('\n')
    print(render_comparison_report(comparison))
    return 0


def cmd_batch(args: argparse.Namespace) -> int:
    """Audit records independently, keeping at most one record in memory."""
    failures = 0
    for path in args.records:
        # Each iteration rebinds ``record``, releasing the previous object; no
        # aggregate list of process images is retained.
        record = load_run_record(path)
        print(f'--- batch audit: {path} (run {record.run_id}) ---')
        print(render_run_report(record))
        unresolved = [
            name for name, obs in record.symbols.items()
            if not obs.status.value == 'resolved'
        ]
        if unresolved:
            failures += 1
            print(f'  flag: not fully resolved: {", ".join(sorted(unresolved))}')
        print('')
    print(f'audited {len(args.records)} record(s); {failures} need follow-up')
    if not args.strict:
        return 0
    return 1 if failures else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='ifunc-diag',
        description='Diagnose which IFUNC implementation two QEMU runs selected.',
    )
    sub = parser.add_subparsers(dest='command', required=True)

    collect = sub.add_parser('collect', help='capture a JSONL execution trace via GDB')
    collect.add_argument('--run-id', required=True)
    collect.add_argument('--target', required=True)
    collect.add_argument('--cpu-label', default='')
    collect.add_argument('--symbol', action='append', required=True,
                         help='symbol to watch; repeat to include a plain import control')
    collect.add_argument('--ifunc-symbol', action='append', default=[],
                         help='subset of --symbol entries that are GNU IFUNC')
    collect.add_argument('--remote', default=None,
                         help='gdbserver address, e.g. localhost:1234 for QEMU -s')
    collect.add_argument('--gdb', default='gdb')
    collect.add_argument('--trace-out', required=True)
    collect.add_argument('target_args', nargs='*',
                         help='target arguments; place them after "--"')
    collect.set_defaults(func=cmd_collect)

    analyze = sub.add_parser('analyze', help='classify a trace and write/read a record')
    analyze.add_argument('trace')
    analyze.add_argument('--record-out')
    analyze.add_argument('--no-static', action='store_true',
                         help='do not open ELF files; trace evidence only')
    analyze.set_defaults(func=cmd_analyze)

    compare = sub.add_parser('compare', help='compare two run records')
    compare.add_argument('run_a')
    compare.add_argument('run_b')
    compare.add_argument('--json-out')
    compare.set_defaults(func=cmd_compare)

    batch = sub.add_parser('batch', help='audit many records without keeping them resident')
    batch.add_argument('records', nargs='+')
    batch.add_argument('--strict', action='store_true',
                       help='exit non-zero if any symbol is not resolved')
    batch.set_defaults(func=cmd_batch)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == '__main__':
    raise SystemExit(main())
