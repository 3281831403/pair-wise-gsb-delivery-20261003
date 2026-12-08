#!/usr/bin/env python3
"""Inspect a rolled-back attempt stored in a tactic-trace JSON record.

Examples
--------
List aborted branches in a compact record::

    python show_failed_attempt.py reports/Equivalence.isEven_reverse.short.json --list

Show the first failed attempt as JSON::

    python show_failed_attempt.py reports/Equivalence.isEven_reverse.short.json

Show a specific branch as readable text::

    python show_failed_attempt.py reports/TraceSamples.sample_rollback.short.json \
        --branch arm0 --text
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

DELIVERY_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(DELIVERY_DIR))

from tracekit.viewer import format_failed_attempt, list_failed_attempts, view_failed_attempt  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("record", type=Path, help="short or full trace JSON produced by tracekit")
    parser.add_argument("--branch", help="aborted branch id (default: first failed branch)")
    parser.add_argument("--list", action="store_true", help="list aborted branches and exit")
    parser.add_argument("--text", action="store_true", help="render a readable summary instead of JSON")
    args = parser.parse_args(argv)

    record = json.loads(args.record.read_text(encoding="utf-8"))
    if args.list:
        print(json.dumps(list_failed_attempts(record), ensure_ascii=False, indent=2))
        return 0

    view = view_failed_attempt(record, args.branch)
    if args.text:
        print(format_failed_attempt(view))
    else:
        print(json.dumps(view, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
