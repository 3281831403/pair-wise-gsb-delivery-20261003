"""Replayable LeanInteract verification for the dependent-pack exercise.

The runner drives a real Lean 4 REPL through LeanInteract:

1. the complete ``Exercise.lean`` is elaborated by the real kernel;
2. the reusable facts are re-checked one at a time in the resulting environment
   so a downstream goal can rely on them;
3. a fresh Lean session reruns a short downstream goal from a clean state;
4. an ``AutoLeanServer`` session-cache is restarted and reused, showing that
   different goals still find the same concrete segment without multiplying
   cache entries;
5. the Python verifier checks empty/non-empty boundaries, same-value boundaries,
   out-of-bounds versus readable results, identity by content, and failure
   isolation;
6. the 200-short-segment resource contract is measured.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from lean_interact import AutoLeanServer, LeanREPLConfig, LeanServer, ReplaySessionCache
from lean_interact.interface import Command, LeanError

try:
    from .pack_verifier import (
        MAX_EVIDENCE_BYTES,
        MAX_PROCESSING_SECONDS,
        run_performance_probe,
        same_length_identity_probe,
        verify_segments,
    )
except ImportError:  # pragma: no cover - direct script execution
    from pack_verifier import (
        MAX_EVIDENCE_BYTES,
        MAX_PROCESSING_SECONDS,
        run_performance_probe,
        same_length_identity_probe,
        verify_segments,
    )

HERE = Path(__file__).resolve().parent
EXERCISE = HERE / "Exercise.lean"

TIME_BUDGET_SECONDS = MAX_PROCESSING_SECONDS
EVIDENCE_BUDGET_BYTES = MAX_EVIDENCE_BYTES

REPLAY_STEPS: list[str] = [
    """example (a b : List Nat) :
        (DependentPack.pack (a ++ b)).val =
          (DependentPack.pack a).val + (DependentPack.pack b).val :=
      DependentPack.packAppend a b""",
    """example (a b : DependentPack.Segment Nat) :
        (DependentPack.appendSegment a b).declared =
          (DependentPack.appendSegment a b).values.length :=
      DependentPack.appendSegment_evidence a b""",
    """example (a b : DependentPack.Segment Nat) (i : Fin a.values.length) :
        DependentPack.read a b i.val = some (a.values.get i) :=
      DependentPack.read_left a b i""",
    """example : DependentPack.sideAt
        (DependentPack.segment [4, 9]) (DependentPack.segment [9, 2]) 2 =
        some DependentPack.Side.right := by
      apply DependentPack.sideAt_right <;> simp""",
    """example : DependentPack.sideAt
        (DependentPack.segment [4, 9]) (DependentPack.emptySegment Nat) 2 =
        none := by
      rw [DependentPack.sideAt_none_iff]
      simp [DependentPack.emptySegment]""",
]

FRESH_GOALS: list[str] = [
    """example (a b : DependentPack.Segment Nat) (i : Fin a.values.length) :
        DependentPack.read a b i.val = some (a.values.get i) :=
      DependentPack.read_left a b i""",
    """example (a b : DependentPack.Segment Nat) (j : Fin b.values.length) :
        DependentPack.read a b (a.values.length + j.val) = some (b.values.get j) :=
      DependentPack.read_right a b j""",
    """example : DependentPack.sideAt
        (DependentPack.segment [4, 9]) (DependentPack.segment [9, 2]) 2 =
        some DependentPack.Side.right := by
      apply DependentPack.sideAt_right <;> simp""",
]


def build_config() -> LeanREPLConfig:
    root = Path(r"F:/GSB/batches/lowlevel-formal-20261209")
    return LeanREPLConfig(
        local_repl_path=root / "tools/lean-interact-repl",
        build_repl=False,
        cache_dir=root / "tools/lean-interact-cache",
        lake_path=root / "tools/lean/lean-4.33.1-windows/bin/lake.exe",
    )


def _valid(response: object) -> bool:
    return not isinstance(response, LeanError) and bool(  # type: ignore[attr-defined]
        response.lean_code_is_valid(allow_sorry=False)
    )


def _errors(response: object) -> list[str]:
    if isinstance(response, LeanError):
        return [response.message]
    return [message.data for message in response.get_errors()]  # type: ignore[attr-defined]


def check_lean_exercise(server: LeanServer) -> dict:
    source = EXERCISE.read_text(encoding="utf-8")
    whole = server.run(Command(cmd=source))
    if not _valid(whole):
        raise AssertionError(f"Exercise.lean failed kernel checks: {_errors(whole)}")
    environment = whole.env  # type: ignore[attr-defined]

    steps: list[dict] = []
    for index, step in enumerate(REPLAY_STEPS):
        response = server.run(Command(cmd=step, env=environment))
        valid = _valid(response)
        steps.append({"step": index, "valid": valid})
        if not valid:
            raise AssertionError(f"replay step {index} failed: {_errors(response)}")

    eval_outputs = [
        message.data
        for message in whole.messages  # type: ignore[attr-defined]
        if message.severity == "info"
    ]
    return {"exercise_valid": True, "replay_steps": steps, "eval_outputs": eval_outputs}


def check_fresh_session(config: LeanREPLConfig) -> dict:
    server = LeanServer(config)
    try:
        source = EXERCISE.read_text(encoding="utf-8")
        whole = server.run(Command(cmd=source))
        if not _valid(whole):
            raise AssertionError(f"fresh exercise failed: {_errors(whole)}")
        environment = whole.env  # type: ignore[attr-defined]
        goals_valid = []
        for index, goal_source in enumerate(FRESH_GOALS):
            goal = server.run(Command(cmd=goal_source, env=environment))
            goals_valid.append(_valid(goal))
            if not _valid(goal):
                raise AssertionError(
                    f"fresh downstream goal {index} failed: {_errors(goal)}"
                )
        return {
            "fresh_session": True,
            "downstream_goal_valid": all(goals_valid),
            "downstream_goal_count": len(goals_valid),
        }
    finally:
        server.kill()


def check_cached_session(config: LeanREPLConfig) -> dict:
    cache = ReplaySessionCache()
    server = AutoLeanServer(config=config, session_cache=cache)
    try:
        source = EXERCISE.read_text(encoding="utf-8")
        first = server.run(Command(cmd=source), add_to_session_cache=True)
        if not _valid(first):
            raise AssertionError(f"cached exercise failed: {_errors(first)}")
        environment = first.env  # type: ignore[attr-defined]
        entries_before = len(cache.keys())

        direct_valid = []
        for goal_source in FRESH_GOALS[:2]:
            direct = server.run(Command(cmd=goal_source, env=environment))
            direct_valid.append(_valid(direct))
            if not _valid(direct):
                raise AssertionError(f"cached environment goal failed: {_errors(direct)}")

        server.restart(verbose=False)
        after_restart_valid = []
        for goal_source in FRESH_GOALS[:2]:
            after_restart = server.run(Command(cmd=goal_source, env=environment))
            after_restart_valid.append(_valid(after_restart))
            if not _valid(after_restart):
                raise AssertionError(f"restarted cached goal failed: {_errors(after_restart)}")
        repeated = server.run(Command(cmd=FRESH_GOALS[0], env=environment))
        if not _valid(repeated):
            raise AssertionError(f"repeated cached goal failed: {_errors(repeated)}")

        entries_after = len(cache.keys())
        return {
            "cached_environment": True,
            "survived_restart": True,
            "repeated_goal_valid": True,
            "differing_goals_valid": all(direct_valid) and all(after_restart_valid),
            "cache_entries_before": entries_before,
            "cache_entries_after": entries_after,
            "cache_entry_growth": entries_after - entries_before,
        }
    finally:
        server.kill()


def check_same_length_cache_identity(config: LeanREPLConfig) -> dict:
    """Keep two same-length definitions in one cache across a restart.

    The cache entries are addressed by their own negative environment ids and
    content, so reading one cannot substitute the other merely because both
    lists have length four.
    """
    cache = ReplaySessionCache()
    server = AutoLeanServer(config=config, session_cache=cache)
    try:
        left = server.run(
            Command(cmd="def leftSample := [7, 7, 0, 9]"),
            add_to_session_cache=True,
        )
        right = server.run(
            Command(cmd="def rightSample := [7, 7, 0, 8]"),
            add_to_session_cache=True,
        )
        if not _valid(left) or not _valid(right):
            raise AssertionError("same-length cache setup failed")
        entries_before = len(cache.keys())

        server.restart(verbose=False)
        left_eval = server.run(Command(cmd="#eval leftSample", env=left.env))
        right_eval = server.run(Command(cmd="#eval rightSample", env=right.env))
        if not _valid(left_eval) or not _valid(right_eval):
            raise AssertionError("same-length cache replay failed")

        left_values = [message.data for message in left_eval.messages if message.severity == "info"]
        right_values = [message.data for message in right_eval.messages if message.severity == "info"]
        entries_after = len(cache.keys())
        return {
            "same_length_records": True,
            "distinct_cached_values": left_values != right_values,
            "left_value": left_values[0] if left_values else None,
            "right_value": right_values[0] if right_values else None,
            "cache_entries_before": entries_before,
            "cache_entries_after": entries_after,
            "cache_entry_growth": entries_after - entries_before,
        }
    finally:
        server.kill()


def check_python_scenarios() -> dict:
    two_nonempty = verify_segments([("left", [4, 9]), ("right", [9, 2])])
    right_empty = verify_segments([("left", [4, 9]), ("right", [])])
    left_empty = verify_segments([("left", []), ("right", [9, 2])])
    both_empty = verify_segments([("left", []), ("right", [])])

    same_value_boundary = (
        two_nonempty.lookup(1).value == two_nonempty.lookup(2).value
        and two_nonempty.lookup(1).segment_id == "left"
        and two_nonempty.lookup(2).segment_id == "right"
    )
    right_empty_tail_unavailable = (
        right_empty.lookup(1).readable
        and not right_empty.lookup(2).readable
        and right_empty.lookup(2).out_of_bounds
    )
    left_empty_moves_right = (
        left_empty.lookup(0).segment_id == "right"
        and left_empty.lookup(1).segment_id == "right"
        and left_empty.lookup(2).out_of_bounds
    )
    both_empty_unavailable = both_empty.total_length == 0 and both_empty.lookup(0).out_of_bounds

    identity = same_length_identity_probe()

    failing = verify_segments(
        [("good", [1, 2]), ("bad", [3, 4, 5]), ("good2", [6])],
        declared_lengths={"bad": 2},
    )
    failure_isolated = (
        not failing.all_verified
        and failing.failure_isolated
        and failing.verdict_for("good").verified
        and failing.verdict_for("good2").verified
        and not failing.verdict_for("bad").verified
        and failing.verdict_for("bad").diagnosis != ""
        and failing.lookup(0).value == 1
        and failing.lookup(2).value == 6
    )

    records = [0, 1, 2, 3, 4]
    whole = verify_segments([("whole", records)])
    split = verify_segments([("left", records[:2]), ("right", records[2:])])
    re_segmentation = (
        whole.merged_values == split.merged_values
        and whole.total_length == split.total_length
        and whole.all_verified
        and split.all_verified
    )

    scenarios = {
        "two_nonempty_verified": two_nonempty.all_verified,
        "length_range_preserved": all(
            report.length_consistent
            for report in (two_nonempty, right_empty, left_empty, both_empty)
        ),
        "same_value_boundary_uses_index": same_value_boundary,
        "right_empty_tail_unavailable": right_empty_tail_unavailable,
        "left_empty_moves_right": left_empty_moves_right,
        "both_empty_unavailable": both_empty_unavailable,
        "identity_probe": identity,
        "failure_isolated": failure_isolated,
        "re_segmentation": re_segmentation,
    }
    return scenarios


def main() -> int:
    config = build_config()

    server = LeanServer(config)
    try:
        lean_result = check_lean_exercise(server)
    finally:
        server.kill()

    fresh_result = check_fresh_session(config)
    cached_result = check_cached_session(config)
    same_length_result = check_same_length_cache_identity(config)
    python_result = check_python_scenarios()
    performance = run_performance_probe(200)

    evidence = {
        "limits": {
            "time_budget_seconds": TIME_BUDGET_SECONDS,
            "evidence_budget_bytes": EVIDENCE_BUDGET_BYTES,
        },
        "lean": lean_result,
        "fresh_session": fresh_result,
        "cached_session": cached_result,
        "same_length_cache": same_length_result,
        "python": python_result,
        "performance": performance,
    }
    print(json.dumps(evidence, ensure_ascii=False, indent=2))

    accepted = (
        lean_result["exercise_valid"]
        and all(step["valid"] for step in lean_result["replay_steps"])
        and fresh_result["fresh_session"]
        and fresh_result["downstream_goal_valid"]
        and fresh_result["downstream_goal_count"] >= 3
        and cached_result["cached_environment"]
        and cached_result["survived_restart"]
        and cached_result["repeated_goal_valid"]
        and cached_result["differing_goals_valid"]
        and cached_result["cache_entry_growth"] == 0
        and same_length_result["same_length_records"]
        and same_length_result["distinct_cached_values"]
        and same_length_result["cache_entry_growth"] == 0
        and python_result["two_nonempty_verified"]
        and python_result["length_range_preserved"]
        and python_result["same_value_boundary_uses_index"]
        and python_result["right_empty_tail_unavailable"]
        and python_result["left_empty_moves_right"]
        and python_result["both_empty_unavailable"]
        and python_result["identity_probe"]["cross_record_recall_rejected"]
        and python_result["identity_probe"]["different_content_keys"]
        and python_result["failure_isolated"]
        and python_result["re_segmentation"]
        and performance["within_time_budget"]
        and performance["within_size_budget"]
        and performance["all_verified"]
    )
    print("ACCEPTED:", accepted)
    return 0 if accepted else 1


if __name__ == "__main__":
    sys.exit(main())
