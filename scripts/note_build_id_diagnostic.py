#!/usr/bin/env python
#-------------------------------------------------------------------------------
# scripts/note_build_id_diagnostic.py
#
# Read-only joint diagnostic for GNU Build ID notes seen through both note
# sections and PT_NOTE segments.
#-------------------------------------------------------------------------------
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from elftools.elf.elffile import ELFFile
from elftools.elf.note_diagnostics import diagnose_notes, report_to_json


def format_text_report(report: dict[str, Any], path: str) -> str:
    summary = report['summary']
    lines = [
        f'ELF note joint diagnostic: {path}',
        (
            f"file_size={report['file_size']} sources={summary['source_count']} "
            f"records={summary['physical_record_count']} "
            f"verified={summary['verified_record_count']} "
            f"build_ids={summary['gnu_build_id_count']} "
            f"conflicting={summary['conflicting_build_ids']}"
        ),
        '',
        'Declared note views:',
    ]

    for source in report['sources']:
        name = f' name={source["name"]!r}' if source['name'] else ''
        lines.append(
            f'  - {source["id"]}: {source["kind"]}{name} '
            f'range=[{source["offset"]}, {source["end"]}) '
            f'size={source["size"]} status={source["range_status"]}'
        )
        if source['message']:
            lines.append(f'      {source["message"]}')
        if source['error']:
            lines.append(f'      error: {source["error"]}')

    lines.extend(['', 'Physical note ranges:'])
    for record in report['records']:
        build_id = (
            f' GNU Build ID={record["build_id"]}'
            if record['is_gnu_build_id']
            else ''
        )
        lines.append(
            f'  - {record["record_id"]} range={record["range"]} '
            f'status={record["status"]} owner={record["owner"]!r} '
            f'type={record["type_name"]!r}{build_id}'
        )
        readers = [source['id'] for source in record['read_by']]
        lines.append(f'      fully read by: {", ".join(readers) if readers else "<none>"}')
        for coverage in record['partial_coverages']:
            lines.append(
                f'      partial declaration {coverage["source"]["id"]} '
                f'source_range={coverage["source_range"]} covered={coverage["covered_range"]} '
                f'uncovered={coverage["uncovered_ranges"]} relation={coverage["relation"]}'
            )
        for issue in record['issues']:
            lines.append(f'      issue: {issue}')

    lines.extend(['', 'Verified GNU Build IDs:'])
    if report['build_ids']:
        for claim in report['build_ids']:
            lines.append(
                f'  - {claim["build_id"]} at {claim["range"]} '
                f'record={claim["record_id"]} sources={", ".join(claim["sources"])}'
            )
    else:
        lines.append('  - none')

    if report['conflicts']:
        lines.extend(['', 'Conflicting Build IDs:'])
        for conflict in report['conflicts']:
            for range_and_id in conflict['ranges']:
                lines.append(f'  - {range_and_id[1]} at {range_and_id[0]}')

    lines.extend(['', 'Unverified or partial ranges:'])
    if report['unverified_ranges']:
        for item in report['unverified_ranges']:
            lines.append(
                f'  - {item["source"]["id"]}: {item["observation_status"]} '
                f'range={item["range"]} reason={item["reason"]}'
            )
    else:
        lines.append('  - none')

    if report['errors']:
        lines.extend(['', 'Diagnostic collection errors:'])
        for error in report['errors']:
            lines.append(f'  - {error}')

    return '\n'.join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description='Joint read-only diagnostic for ELF note/Build ID views.',
    )
    parser.add_argument('elf_file', help='Path to the ELF file to inspect.')
    parser.add_argument(
        '--json',
        action='store_true',
        help='Print the complete machine-readable JSON report.',
    )
    parser.add_argument(
        '--indent',
        type=int,
        default=2,
        help='JSON indentation width (default: 2).',
    )
    args = parser.parse_args(argv)

    with ELFFile.load_from_path(args.elf_file) as elffile:
        report = diagnose_notes(elffile)

    if args.json:
        print(report_to_json(report, args.indent))
    else:
        print(format_text_report(report, args.elf_file))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
