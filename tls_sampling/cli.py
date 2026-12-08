"""
Command line interface for TLS sample analysis.

Two subcommands:

* ``template`` - inspect the ELF PT_TLS template on its own (initial values,
  no sample log or running program involved).
* ``query``    - join a sample log with the ELF templates and report what each
  thread observed at a stop.  Default output keeps only the requested
  variables/threads; the sample files are streamed, not loaded wholesale.
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import List, Optional, Sequence

from .analyzer import TlsAnalyzer
from .elf_template import TlsTemplate
from .model import VariableRef
from .samples import SampleLog


def _parse_variable(token: str) -> VariableRef:
    module_id, separator, variable = token.partition(':')
    if not separator or not module_id or not variable:
        raise argparse.ArgumentTypeError(
            f"variable must be MODULE:NAME, got {token!r}"
        )
    return VariableRef(module_id=module_id, variable=variable)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='tls-sampling',
        description='Per-thread TLS analysis from ELF templates and samples',
    )
    sub = parser.add_subparsers(dest='command', required=True)

    template = sub.add_parser(
        'template', help='show the PT_TLS template (initial values) of an ELF'
    )
    template.add_argument('elf', help='path to the shared object / ELF file')

    query = sub.add_parser(
        'query', help='report per-thread TLS values from a sample log'
    )
    query.add_argument(
        'samples', nargs='+', help='JSONL sample log file(s)'
    )
    query.add_argument(
        '-v',
        '--variable',
        action='append',
        type=_parse_variable,
        default=None,
        metavar='MODULE:NAME',
        help='restrict output to this variable (repeatable)',
    )
    query.add_argument(
        '-t',
        '--thread',
        action='append',
        type=int,
        default=None,
        help='restrict output to this thread id (repeatable)',
    )
    query.add_argument('-r', '--run-id', default=None)
    query.add_argument('-s', '--stop-id', default=None)
    query.add_argument(
        '--group-by-thread',
        action='store_true',
        help='nest the JSON output under thread ids',
    )
    return parser


def _run_template(args: argparse.Namespace) -> int:
    with TlsTemplate(args.elf) as template:
        if not template.has_tls:
            print(json.dumps({'path': args.elf, 'has_tls': False}, indent=2))
            return 0
        symbols = []
        for symbol in template.iter_symbols():
            symbols.append(
                {
                    'name': symbol.name,
                    'offset': symbol.offset,
                    'size': symbol.size,
                    'initial_value': symbol.initial_value,
                    'initial_bytes_hex': symbol.initial_bytes.hex(),
                }
            )
        print(
            json.dumps(
                {
                    'path': args.elf,
                    'has_tls': True,
                    'tls_file_size': template.tls_file_size,
                    'tls_memory_size': template.tls_memory_size,
                    'initial_block_hex': template.initial_block().hex(),
                    'variables': symbols,
                },
                indent=2,
            )
        )
    return 0


def _run_query(args: argparse.Namespace) -> int:
    log = SampleLog(args.samples)
    with TlsAnalyzer(log) as analyzer:
        variables: Optional[Sequence[VariableRef]] = args.variable
        thread_ids: Optional[Sequence[int]] = args.thread
        if args.group_by_thread:
            result = analyzer.query_grouped_by_thread(
                variables=variables,
                thread_ids=thread_ids,
                run_id=args.run_id,
                stop_id=args.stop_id,
            )
            payload = {
                str(tid): [cell.to_dict() for cell in cells]
                for tid, cells in result.items()
            }
        else:
            cells = analyzer.query(
                variables=variables,
                thread_ids=thread_ids,
                run_id=args.run_id,
                stop_id=args.stop_id,
            )
            payload = [cell.to_dict() for cell in cells]
    print(json.dumps(payload, indent=2))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == 'template':
        return _run_template(args)
    return _run_query(args)


if __name__ == '__main__':
    sys.exit(main())
