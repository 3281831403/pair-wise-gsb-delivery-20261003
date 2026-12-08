"""End-to-end acceptance driver for the Coq stepwatch exercise.

Runs the slow exercise before/after with warm-up + repeated short compiles,
the unclosed sample, the waiting-state prefix step, and the three independent
prefix-length checks.  Writes a Markdown report and machine-readable JSON.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from coq_stepwatch.coqc_backend import dominant_step, measure_file  # noqa: E402
from coq_stepwatch.model import StepStatus  # noqa: E402
from coq_stepwatch.report import render_comparison, render_run  # noqa: E402
from coq_stepwatch.stats import measure_repeated  # noqa: E402
from coq_stepwatch.step import step_file  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=4)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--outdir", default=os.path.join(ROOT, "reports"))
    parser.add_argument(
        "--coqc", default=os.environ.get("COQC", "coqc")
    )
    args = parser.parse_args()
    os.makedirs(args.outdir, exist_ok=True)

    before_path = os.path.join(ROOT, "samples", "slow_exercise", "before.v")
    after_path = os.path.join(ROOT, "samples", "slow_exercise", "after.v")
    unclosed_path = os.path.join(ROOT, "samples", "unclosed", "unclosed.v")

    before = measure_repeated(
        before_path,
        runs=args.runs,
        warmup_runs=args.warmup,
        coqc=args.coqc,
    )
    after = measure_repeated(
        after_path,
        runs=args.runs,
        warmup_runs=args.warmup,
        coqc=args.coqc,
    )

    unclosed = measure_file(unclosed_path, coqc=args.coqc)
    waiting = step_file(before_path, up_to=5, coqc=args.coqc)
    prefix_checks = _compile_prefix_checks(args.coqc)

    comparison = render_comparison(before, after)
    dominant = dominant_step(before.runs[0])

    lines = [
        "# Coq Stepwatch Acceptance Report",
        "",
        f"runs per version: {args.runs} (after {args.warmup} warm-up compile)",
        "",
        "## Before/after, aligned by declaration",
        "```",
        comparison,
        "```",
        "",
        "## Dominant step after warm-up",
        (
            f"line {dominant.line} `{dominant.declaration}` "
            f"median wall time is reported per sentence above."
            if dominant
            else "no measured step"
        ),
        "",
        "## Unclosed (syntactically legal, never closed)",
        "```",
        render_run(unclosed),
        "```",
        "",
        "## Waiting vs measured (prefix step)",
        "```",
        render_run(waiting),
        "```",
        "",
        "## Prefix-length lemma independent checks",
    ]
    for name, ok in prefix_checks.items():
        lines.append(f"- {name}: {'PASS' if ok else 'FAIL'}")

    report_path = os.path.join(args.outdir, "acceptance.md")
    with open(report_path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")

    payload = {
        "before": _serialize(before),
        "after": _serialize(after),
        "unclosed_closed": unclosed.closed,
        "unclosed_final_status": unclosed.steps[-1].status.value,
        "waiting_statuses": [step.status.value for step in waiting.steps],
        "prefix_checks": prefix_checks,
    }
    json_path = os.path.join(args.outdir, "acceptance.json")
    with open(json_path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False)

    print("\n".join(lines))
    print(f"\nwrote {report_path}")
    print(f"wrote {json_path}")
    all_checks_ok = all(prefix_checks.values()) and unclosed.steps[-1].status is StepStatus.FAILED
    return 0 if all_checks_ok else 1


def _compile_prefix_checks(coqc: str) -> dict[str, bool]:
    mapping = ["-Q", "samples", "PrefixLab"]
    files = [
        "samples/prefix_lemmas/prefix_length.v",
        "samples/prefix_lemmas/check_empty.v",
        "samples/prefix_lemmas/check_overshoot.v",
        "samples/prefix_lemmas/check_general.v",
    ]
    results: dict[str, bool] = {}
    for relative in files:
        proc = subprocess.run(
            [coqc, *mapping, os.path.join(ROOT, relative)],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        results[os.path.basename(relative)] = proc.returncode == 0
    return results


def _serialize(repeated) -> dict:
    return {
        "path": repeated.path,
        "closed": repeated.closed,
        "steps": [
            {
                "key": stats.key,
                "status": stats.status.value,
                "runs": stats.runs,
                "wall_median_s": stats.wall_median_s,
                "wall_min_s": stats.wall_min_s,
                "wall_max_s": stats.wall_max_s,
                "iqr_s": stats.iqr_s,
                "cv": stats.cv,
                "peak_ws_mb": stats.peak_ws_mb,
            }
            for stats in repeated.stats_by_declaration().values()
        ],
    }


if __name__ == "__main__":
    sys.exit(main())
