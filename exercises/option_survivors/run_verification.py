"""Replayable LeanInteract verification for the ``option-survivors`` exercise.

The runner drives a real Lean 4 REPL through :mod:`lean_interact` in small,
replayable steps:

1. the complete ``Exercise.lean`` is elaborated by the real kernel;
2. the reusable lemmas are re-checked one at a time against the running
   environment so a downstream goal can rely on them;
3. the Python :mod:`segment_verifier` checks the same scenarios, including the
   swapped-segment case where counts agree but the ordered survivors differ.

It also enforces the resource contract: 200 short segments must finish within
the time budget and the serialized evidence must stay below the size budget.
"""

from __future__ import annotations

import json
import sys
import time
from dataclasses import asdict
from pathlib import Path

from lean_interact import LeanREPLConfig, LeanServer
from lean_interact.interface import Command

from segment_verifier import verify_segments

HERE = Path(__file__).resolve().parent
EXERCISE = HERE / "Exercise.lean"

# Resource budgets from the exercise contract.
TIME_BUDGET_SECONDS = 12.0
EVIDENCE_BUDGET_BYTES = 16 * 1024 * 1024

# Small, independently replayable kernel checks. Each entry is a self-contained
# command that only depends on the core library lemmas.
REPLAY_STEPS: list[str] = [
    """theorem replay_survivorCount (a b : List (Option Nat)) (q : Nat) :
        (List.filterMap id (a ++ b)).count q =
          (List.filterMap id a).count q + (List.filterMap id b).count q := by
      rw [List.filterMap_append, List.count_append]""",
    """theorem replay_survivorsOrder (a b : List (Option Nat)) :
        List.filterMap id (a ++ b) = List.filterMap id a ++ List.filterMap id b := by
      rw [List.filterMap_append]""",
    """theorem replay_countAllSegments (segments : List (List (Option Nat))) (q : Nat) :
        (List.filterMap id segments.flatten).count q =
          (segments.map (fun seg => (List.filterMap id seg).count q)).sum := by
      rw [List.filterMap_flatten, List.count_flatten, List.map_map]; rfl""",
]


def build_config() -> LeanREPLConfig:
    """Resolve the local, pre-built Lean REPL used by the benchmark image."""
    root = Path(r"F:/GSB/batches/lowlevel-formal-20261209")
    return LeanREPLConfig(
        local_repl_path=root / "tools/lean-interact-repl",
        build_repl=False,
        cache_dir=root / "tools/lean-interact-cache",
        lake_path=root / "tools/lean/lean-4.33.1-windows/bin/lake.exe",
    )


def check_lean_exercise(server: LeanServer) -> dict:
    """Elaborate the whole exercise file and the replay steps in the kernel."""
    source = EXERCISE.read_text(encoding="utf-8")
    whole = server.run(Command(cmd=source))
    if not whole.lean_code_is_valid(allow_sorry=False):
        errors = [m.data for m in whole.get_errors()]
        raise AssertionError(
            f"Exercise.lean failed kernel checks: {errors}"
        )

    steps: list[dict] = []
    for index, step in enumerate(REPLAY_STEPS):
        response = server.run(Command(cmd=step))
        valid = response.lean_code_is_valid(allow_sorry=False)
        steps.append({"step": index, "valid": valid})
        if not valid:
            raise AssertionError(
                f"replay step {index} failed: "
                f"{[m.data for m in response.get_errors()]}"
            )

    eval_outputs = [m.data for m in whole.messages if m.severity == "info"]
    return {"exercise_valid": True, "replay_steps": steps, "eval_outputs": eval_outputs}


def build_scenarios() -> tuple[
    list[tuple[str, list[int | None]]],
    dict[str, tuple[int, list[int]]],
]:
    """Hand-written edge cases plus the swapped-segment observation."""
    segments: list[tuple[str, list[int | None]]] = [
        ("mixed", [None, 0, 1, None, 0]),
        ("zero-gap", [0, None, 0]),
        ("only-missing", [None, None]),
        ("empty", []),
        ("repeated", [7, 7, 7]),
        ("recorded-zero", [0]),
    ]
    expectations = {
        # target is 0: missing values must not be counted as zeros.
        "mixed": (2, [0, 1, 0]),
        "zero-gap": (2, [0, 0]),
        "only-missing": (0, []),
        "empty": (0, []),
        "repeated": (0, [7, 7, 7]),
        "recorded-zero": (1, [0]),
    }
    return segments, expectations


def check_python_scenarios() -> dict:
    segments, expectations = build_scenarios()
    report = verify_segments(0, segments, expectations=expectations)

    # Swapping two non-empty segments keeps the count but changes the order.
    forward = verify_segments(0, [("a", [1, 0]), ("b", [0, 2])])
    swapped = verify_segments(0, [("b", [0, 2]), ("a", [1, 0])])
    swap_preserves_count = forward.total_count == swapped.total_count == 2
    swap_changes_order = forward.ordered_survivors != swapped.ordered_survivors

    # A failing segment keeps its own diagnosis and blocks aggregate success.
    failing = verify_segments(
        0,
        [("good", [0]), ("bad", [0])],
        expectations={"good": (1, [0]), "bad": (9, [0])},
    )
    bad_verdict = failing.verdict_for("bad")
    good_verdict = failing.verdict_for("good")
    failure_isolated = (
        not failing.all_verified
        and not bad_verdict.verified
        and good_verdict.verified
        and bad_verdict.diagnosis != ""
        and good_verdict.diagnosis == ""
    )

    # Evidence attribution is by id, not by equal content.
    twin_a = verify_segments(0, [("a", [0, 0]), ("b", [0, 0])]).verdict_for("a")
    twin_b = verify_segments(0, [("a", [0, 0]), ("b", [0, 0])]).verdict_for("b")
    attribution_distinct = twin_a.segment_id == "a" and twin_b.segment_id == "b"

    return {
        "all_scenarios_verified": report.all_verified,
        "total_count": report.total_count,
        "flattened_count": report.flattened_count,
        "ordered_survivors": list(report.ordered_survivors),
        "swap_preserves_count": swap_preserves_count,
        "swap_changes_order": swap_changes_order,
        "failure_isolated": failure_isolated,
        "attribution_distinct": attribution_distinct,
        "verdicts": [asdict(v) for v in report.verdicts],
    }


def run_performance_probe() -> dict:
    """200 short segments: time the checks and measure the evidence size."""
    segments = [(f"seg-{i}", [None, i % 5, None, 0]) for i in range(200)]
    start = time.perf_counter()
    report = verify_segments(0, segments)
    elapsed = time.perf_counter() - start

    evidence = json.dumps([asdict(v) for v in report.verdicts], ensure_ascii=False).encode("utf-8")
    return {
        "segment_count": len(segments),
        "elapsed_seconds": round(elapsed, 4),
        "within_time_budget": elapsed < TIME_BUDGET_SECONDS,
        "evidence_bytes": len(evidence),
        "within_size_budget": len(evidence) < EVIDENCE_BUDGET_BYTES,
        "total_count": report.total_count,
    }


def main() -> int:
    config = build_config()
    server = LeanServer(config)
    try:
        lean_result = check_lean_exercise(server)
    finally:
        server.kill()

    python_result = check_python_scenarios()
    performance = run_performance_probe()
    evidence = {"lean": lean_result, "python": python_result, "performance": performance}

    print(json.dumps(evidence, ensure_ascii=False, indent=2))
    accepted = (
        lean_result["exercise_valid"]
        and all(step["valid"] for step in lean_result["replay_steps"])
        and python_result["all_scenarios_verified"]
        and python_result["swap_preserves_count"]
        and python_result["swap_changes_order"]
        and python_result["failure_isolated"]
        and python_result["attribution_distinct"]
        and performance["within_time_budget"]
        and performance["within_size_budget"]
    )
    print("ACCEPTED:", accepted)
    return 0 if accepted else 1


if __name__ == "__main__":
    sys.exit(main())
