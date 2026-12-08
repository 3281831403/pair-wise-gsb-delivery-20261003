from __future__ import annotations

import argparse
import json
import os
import sys

from .coqc_backend import dominant_step, measure_file
from .report import render_comparison, render_run
from .step import step_file
from .stats import measure_repeated


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="coq-stepwatch",
        description="Per-sentence Coq timings aligned with real coqc execution boundaries.",
    )
    parser.add_argument("--coqc", default=os.environ.get("COQC", "coqc"))
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--goal-limit", type=int, default=160)
    sub = parser.add_subparsers(dest="command", required=True)

    once = sub.add_parser("once", help="compile one file once and list every step")
    once.add_argument("file")
    once.add_argument("--coq-arg", action="append", default=[])

    compare = sub.add_parser("compare", help="repeated runs of two versions")
    compare.add_argument("before")
    compare.add_argument("after")
    compare.add_argument("--select", nargs="*", default=None)
    compare.add_argument("--json", dest="json_path", default=None)
    compare.add_argument("--coq-arg", action="append", default=[])

    live = sub.add_parser("step", help="compile a prefix; later steps stay waiting")
    live.add_argument("file")
    live.add_argument("--up-to", type=int, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "once":
        result = measure_file(
            args.file, coqc=args.coqc, extra_args=tuple(args.coq_arg)
        )
        print(render_run(result, goal_limit=args.goal_limit))
        top = dominant_step(result)
        if top is not None:
            print(f"\ndominant step: line {top.line} {top.declaration} ({top.wall_s:.3f}s)")
        return result.returncode

    if args.command == "compare":
        before = measure_repeated(
            args.before,
            runs=args.runs,
            warmup_runs=args.warmup,
            coqc=args.coqc,
            extra_args=tuple(args.coq_arg),
            goal_limit=args.goal_limit,
        )
        after = measure_repeated(
            args.after,
            runs=args.runs,
            warmup_runs=args.warmup,
            coqc=args.coqc,
            extra_args=tuple(args.coq_arg),
            goal_limit=args.goal_limit,
        )
        print(render_comparison(before, after, declarations=args.select))
        if args.json_path:
            _write_json(args.json_path, before, after)
        return 0 if before.closed and after.closed else 1

    result = step_file(args.file, up_to=args.up_to, coqc=args.coqc)
    print(render_run(result, goal_limit=args.goal_limit))
    return result.returncode


def _write_json(path: str, before, after) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    payload = {
        "before": _serialize(before),
        "after": _serialize(after),
    }
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False)


def _serialize(repeated) -> dict:
    return {
        "path": repeated.path,
        "closed": repeated.closed,
        "steps": [
            {
                "declaration": key,
                "status": stats.status.value,
                "runs": stats.runs,
                "wall_median_s": stats.wall_median_s,
                "wall_min_s": stats.wall_min_s,
                "wall_max_s": stats.wall_max_s,
                "iqr_s": stats.iqr_s,
                "cv": stats.cv,
                "peak_ws_mb": stats.peak_ws_mb,
            }
            for key, stats in repeated.stats_by_declaration().items()
        ],
    }


if __name__ == "__main__":
    sys.exit(main())
