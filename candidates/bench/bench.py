"""Generate and check ~100 mixed candidates to measure cost.

The synthetic batch reuses the seven real midpoint exercise templates and
repeats them under fresh candidate names until the requested size is reached.
Because the checker interns every message in one table, the many failing
copies that share identical error text do not multiply Python memory.

To run::

    python -m candidates.bench.bench --count 105 --jobs 4
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import tracemalloc
from pathlib import Path

from candidates._test_support import COQC, COQLIB, HAVE_ROCQ
from candidates.checker import Candidate, check_candidates


EXERCISE_DIR = Path(__file__).resolve().parents[1] / "exercises" / "midpoint"


def generate_candidates(count: int):
    templates = sorted(EXERCISE_DIR.glob("*.v"))
    candidates = []
    for i in range(count):
        template = templates[i % len(templates)]
        source = template.read_text(encoding="utf-8")
        candidates.append(Candidate(
            name=f"cand_{i:03d}_{template.stem}",
            declaration=f"{template.stem}_copy_{i:03d}",
            source=source))
    return candidates


def driver_factory():
    from alectryon.serapi import SerAPI
    return SerAPI(args=(f"--coqlib={COQLIB}",), fpath="candidate.v")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=105)
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--deadline", type=float, default=None)
    parser.add_argument("--no-compiler", action="store_true")
    parser.add_argument("--report", type=Path, default=None)
    args = parser.parse_args(argv)

    if not HAVE_ROCQ:
        print("Rocq toolchain not available; skipping benchmark.")
        return 0

    candidates = generate_candidates(args.count)
    started = time.monotonic()
    tracemalloc.start()
    report = check_candidates(
        candidates, driver_factory,
        coqc=None if args.no_compiler else str(COQC),
        jobs=args.jobs, deadline=args.deadline, quiet=True)
    _current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    elapsed = time.monotonic() - started

    # Measure the cost of duplicate messages explicitly.
    total_message_slots = sum(
        len(c["messages"]) for c in report["candidates"])
    distinct_messages = len(report["messages"])

    stats = {
        "candidates": args.count,
        "jobs": args.jobs,
        "elapsed_seconds": round(elapsed, 3),
        "peak_python_bytes": peak,
        "summary": report["summary"],
        "message_references": total_message_slots,
        "distinct_messages_stored": distinct_messages,
        "duplication_factor": round(
            total_message_slots / max(distinct_messages, 1), 2),
    }
    print(json.dumps(stats, indent=2))
    if args.report is not None:
        args.report.write_text(
            json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
