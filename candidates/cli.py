"""Command line entry point for batch candidate checking.

Usage::

    python -m candidates.cli candidates/exercises/midpoint/*.v \
        --jobs 4 --deadline 60 --report report.json

Each ``.v`` file is treated as one named candidate: the file name (without
extension) becomes the candidate name, and its first top-level declaration
name is recorded so that candidates sharing identical error text can still be
told apart in the report.
"""

from __future__ import annotations

from typing import List, Optional, Sequence

import argparse
import glob
import re
import sys
from pathlib import Path

from .checker import Candidate, Verdict, check_candidates, write_report

DECLARATION_RE = re.compile(
    r"^\s*(?:Local\s+|Global\s+|#[^.]*\.\s*)*"
    r"(?:Lemma|Theorem|Fact|Remark|Corollary|Proposition|Definition|Example)\s+"
    r"(?P<name>[A-Za-z_][A-Za-z0-9_']*)",
    re.MULTILINE)


def declaration_name(source: str) -> str:
    """Return the name of the first top-level declaration in ``source``."""
    match = DECLARATION_RE.search(source)
    return match.group("name") if match else "<unknown>"


def load_candidates(paths: Sequence[Path]) -> List[Candidate]:
    candidates = []
    expanded: List[Path] = []
    for path in paths:
        if any(ch in str(path) for ch in "*?["):
            matches = sorted(glob.glob(str(path), recursive=True))
            expanded.extend(Path(m) for m in matches)
        else:
            expanded.append(path)
    for path in expanded:
        source = path.read_text(encoding="utf-8")
        candidates.append(Candidate(
            name=path.stem,
            declaration=declaration_name(source),
            source=source))
    return candidates


def default_driver_factory(coqlib: Optional[str] = None):
    from alectryon.serapi import SerAPI
    args = ("--coqlib=" + coqlib,) if coqlib else ()
    return lambda: SerAPI(args=args, fpath="candidate.v")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Batch-check named Coq proof candidates.")
    parser.add_argument("candidates", nargs="+", type=Path,
                        help=".v files, one candidate per file")
    parser.add_argument("--report", type=Path, default=None,
                        help="write the JSON report to this file")
    parser.add_argument("--jobs", type=int, default=1,
                        help="number of candidates to check concurrently")
    parser.add_argument("--deadline", type=float, default=None,
                        help="total wall-clock budget in seconds")
    parser.add_argument("--per-candidate-timeout", type=float, default=120.0)
    parser.add_argument("--coqc", default="coqc",
                        help="path to the standalone coqc binary")
    parser.add_argument("--coqlib", default=None,
                        help="explicit --coqlib passed to the SerAPI driver")
    parser.add_argument("--no-compiler", action="store_true",
                        help="skip the independent coqc cross-check")
    parser.add_argument("--quiet", action="store_true",
                        help="do not print per-candidate progress")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    candidates = load_candidates(args.candidates)
    report = check_candidates(
        candidates,
        default_driver_factory(args.coqlib),
        coqc=None if args.no_compiler else args.coqc,
        jobs=args.jobs,
        deadline=args.deadline,
        per_candidate_timeout=args.per_candidate_timeout,
        quiet=args.quiet)
    if args.report is not None:
        write_report(report, args.report)
    if not args.quiet:
        print(report["summary"])
    failed = report["summary"][Verdict.FAIL.value]
    unchecked = report["summary"][Verdict.UNCHECKED.value]
    # Failures are expected outcomes for a "failure case" candidate, so the
    # CLI succeeds as long as every candidate was actually checked.
    return 1 if unchecked else 0


if __name__ == "__main__":
    sys.exit(main())
