"""Tests for the 74875 tactic-trace delivery.

The offline tests replay captured real REPL responses from
``tactic_trace_delivery/fixtures`` and validate branch classification,
budget markers, macro-step dedup safety, and same-name fact resolution.

The live tests independently compile the Lean samples with ``lean.exe`` and
drive the real LeanInteract REPL; they skip when the local toolchain is absent.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DELIVERY = REPO_ROOT / "tactic_trace_delivery"
sys.path.insert(0, str(DELIVERY))

from tracekit.analyzer import (  # noqa: E402
    analyze_batch,
    build_arm_replay_command,
    merge_observations,
    strip_hash_commands,
)
from tracekit.model import compile_lean_file  # noqa: E402
from tracekit.viewer import format_failed_attempt, view_failed_attempt  # noqa: E402
from tracekit.lean_runner import DeliveryPaths, LeanTraceRunner  # noqa: E402
from lean_interact import Command  # noqa: E402


FIXTURES = DELIVERY / "fixtures"
LEAN_DIR = DELIVERY / "lean"


def _batch(fixture_name: str, lean_name: str, sample_id: str):
    raw = json.loads((FIXTURES / fixture_name).read_text(encoding="utf-8"))
    code = strip_hash_commands((LEAN_DIR / lean_name).read_text(encoding="utf-8"))
    return analyze_batch(code, raw, sample_id=sample_id, source_file=lean_name), code


def test_equivalence_rollback_and_same_name_resolution():
    batch, code = _batch("equivalence_response.json", "Equivalence.lean", "Equivalence")
    report = batch.reports["isEven_reverse"]

    assert report.outcome == "rollback"
    assert report.committed_branch_id == "arm1"
    assert [b.branch_id for b in report.branches] == ["arm0", "arm1"]

    failed = report.branch("arm0")
    committed = report.branch("arm1")
    assert failed.outcome == "aborted" and failed.evaluated
    assert committed.outcome == "committed" and committed.closed
    assert committed.goals_after_count == 0

    decomposition_steps = [
        s for s in report.steps
        if s.branch_id == "arm0"
        and s.tactic_name in {"Lean.Parser.Tactic.constructor", "Lean.Parser.Tactic.refine"}
    ]
    split_steps = [s for s in decomposition_steps if s.goal_effect == "split" and len(s.goals_after) == 2]
    assert split_steps

    witness_advance = [
        step
        for step in report.steps
        if step.branch_id == "arm0"
        and (
            step.tactic_name == "Lean.cdot"
            or (
                step.tactic_name == "Lean.Parser.Tactic.exact"
                and step.text.strip() == "exact n / 2"
            )
        )
        and step.goal_effect == "advanced"
        and len(step.goals_before) == 2
        and len(step.goals_after) == 1
    ]
    assert witness_advance
    witness_exact = [
        step
        for step in report.steps
        if step.branch_id == "arm0"
        and step.tactic_name == "Lean.Parser.Tactic.exact"
        and step.text.strip() == "exact n / 2"
    ]
    assert witness_exact and witness_exact[0].goal_effect == "closed"
    assert witness_exact[0].goals_after == []
    progression = failed.goal_progression
    assert any(
        item["goals_before"] == 2 and item["goals_after"] == 1 and item["effect"] == "advanced"
        for item in progression
    )

    winning_exact = [
        s for s in report.steps
        if s.delivery_status == "committed" and "exact parity_bridge n h" in s.text
    ]
    assert winning_exact
    assert winning_exact[0].used_constants == ["TacticTraceDelivery.parity_bridge"]

    resolution = next(r for r in report.same_name_resolutions if r.name == "parity_bridge")
    assert resolution.selected.qualified_name == "TacticTraceDelivery.parity_bridge"
    assert resolution.selected.participates_in_final_proof is True
    candidate_kinds = {(c.binding_kind, c.qualified_name, c.branch_id) for c in resolution.candidates}
    assert ("aux_lemma", "TacticTraceDelivery.parity_bridge", "arm1") in candidate_kinds
    assert ("local_hypothesis", "<local:parity_bridge>", "arm0") in candidate_kinds

    short = report.short_record()
    assert json.dumps(short, ensure_ascii=False)  # JSON-serializable
    assert short["committed_branch_id"] == "arm1"
    assert any(f["branch_id"] == "arm0" for f in short["failed_attempts"])
    view = report.get_failed_attempt("arm0")
    assert view is not None and view["observations"]

    serialized_short = json.loads(json.dumps(short, ensure_ascii=False))
    short_view = view_failed_attempt(serialized_short, "arm0")
    assert short_view["branch_id"] == "arm0"
    assert short_view["observations"]
    rendered = format_failed_attempt(short_view)
    assert "Failed attempt arm0" in rendered and "2 -> 1" in rendered

    replay_cmd = build_arm_replay_command(code, report, failed)
    assert replay_cmd is not None
    assert "namespace TacticTraceDelivery" in replay_cmd
    assert "__trace_replay_isEven_reverse_arm0" in replay_cmd
    assert "parity_bridge" in replay_cmd
    assert "refine ⟨?w, ?h⟩" in replay_cmd
    assert "e (n : Nat)" not in replay_cmd  # regression: signature slice off-by-one


def test_pair_samples_one_condition_and_macro_steps_not_duplicated():
    batch, _ = _batch("trace_samples_response.json", "TraceSamples.lean", "TraceSamples")
    rollback = batch.reports["sample_rollback"]
    success = batch.reports["sample_first_success"]

    assert rollback.outcome == "rollback"
    assert rollback.committed_branch_id == "arm1"
    assert rollback.branch("arm1").source_text.strip().startswith("exact parity_cert_all")

    assert success.outcome == "first_success"
    assert success.committed_branch_id == "arm0"
    assert success.branch("arm0").outcome == "committed"
    skipped = success.branch("arm1")
    assert skipped.outcome == "skipped" and not skipped.evaluated

    macro_steps = [
        s for s in success.steps
        if s.branch_id == "arm0"
        and not s.is_structural
        and s.macro_generated
        and (
            s.text.splitlines()[0].startswith("have hmod")
            or s.text.splitlines()[0].startswith("exact hmod")
        )
    ]
    assert len(macro_steps) == 2
    assert len({s.step_id for s in macro_steps}) == 2
    assert all(s.position_kind == "synthetic" for s in macro_steps)
    first_range = macro_steps[0].range
    second_range = macro_steps[1].range
    assert first_range is not None and second_range is not None
    assert first_range.start == second_range.start
    assert first_range.finish == second_range.finish
    assert first_range.synthetic and second_range.synthetic
    assert all(s.delivery_status == "committed" for s in macro_steps)

    gated_step = next(
        s
        for s in success.steps
        if s.branch_id == "arm0"
        and s.tactic_name == "Lean.Parser.Tactic.exact"
        and s.text.strip() == "exact gated_mod_cases n hcond"
    )
    assert gated_step.delivery_status == "committed"
    assert gated_step.goal_effect == "closed"
    assert gated_step.used_constants == [
        "TacticTraceDelivery.TraceSamples.gated_mod_cases"
    ]
    assert "hcond" in gated_step.mentions
    assert gated_step.ordinal > max(s.ordinal for s in macro_steps)

    source = (LEAN_DIR / "TraceSamples.lean").read_text(encoding="utf-8")
    assert _first_block(source, "sample_rollback") == _first_block(source, "sample_first_success")
    assert "hcond : n % 2 = 1" in _theorem_header(source, "sample_rollback")
    assert "hcond : n % 2 = 0" in _theorem_header(source, "sample_first_success")


def test_budget_storm_markers_keep_winner_and_summaries():
    batch, _ = _batch("budget_storm_response.json", "BudgetStorm.lean", "BudgetStorm")
    storm = batch.reports["storm_demo"]

    assert storm.outcome == "budget_storm"
    assert len(storm.branches) == 41
    assert storm.committed_branch_id == "arm40"
    assert storm.branch("arm40").closed
    assert "omega" in storm.branch("arm40").source_text

    budgeted = storm.short_record(trace_budget=12)
    assert budgeted["truncated"] is True
    assert len(budgeted["omissions"]) == 1
    marker = budgeted["omissions"][0]
    assert marker["omitted_count"] == 28
    assert marker["retained_count"] == 12
    assert marker["budget"] == 12
    assert len(budgeted["branches"]) == 41
    assert len(budgeted["failed_attempts"]) == 40
    assert any(s["branch_id"] == "arm40" and "omega" in s["tactic"] for s in budgeted["committed_steps"])

    unbudgeted = storm.short_record(trace_budget=None)
    assert unbudgeted["truncated"] is False
    assert len(unbudgeted["observed_failed_steps"]) == 40


def test_merge_observations_keeps_synthetic_same_position_events():
    events = [
        {"id": "macro-have", "channel": "tree", "text": "have hmod := ...",
         "pos": {"line": 62, "column": 6}, "synthetic": True},
        {"id": "macro-exact", "channel": "tree", "text": "exact hmod",
         "pos": {"line": 62, "column": 6}, "synthetic": True},
        {"id": "ctor-tree", "channel": "tree", "text": "constructor",
         "pos": {"line": 13, "column": 4}, "synthetic": False},
        {"id": "ctor-flat", "channel": "flat", "text": "constructor",
         "pos": {"line": 13, "column": 4}, "synthetic": False},
    ]
    merged = merge_observations(events)
    assert {item["id"] for item in merged} == {"macro-have", "macro-exact", "ctor-tree"}
    synthetic = [item for item in merged if item["id"].startswith("macro")]
    assert len(synthetic) == 2
    assert all(item.get("position_ambiguous") for item in synthetic)
    ctor = next(item for item in merged if item["id"] == "ctor-tree")
    assert set(ctor["channels"]) == {"tree", "flat"}


def test_goal_only_command_carries_no_trace_options():
    request = Command(cmd="theorem goal_only_smoke : True := trivial")
    dumped = request.model_dump(exclude_none=True, by_alias=True)
    assert "infotree" not in dumped
    assert "allTactics" not in dumped
    assert "declarations" not in dumped
    assert "setOptions" not in dumped


def _first_block(code: str, theorem: str) -> str:
    lines = code.splitlines()
    theorem_idx = next(i for i, line in enumerate(lines) if re.match(rf"^theorem\s+{theorem}\b", line))
    first_idx = next(i for i in range(theorem_idx, len(lines)) if re.match(r"^\s*first\b", lines[i]))
    end = len(lines)
    for j in range(first_idx + 1, len(lines)):
        if lines[j] and not lines[j][0].isspace():
            end = j
            break
    return "\n".join(lines[first_idx:end]).rstrip()


def _theorem_header(code: str, theorem: str) -> str:
    return next(line for line in code.splitlines() if re.match(rf"^theorem\s+{theorem}\b", line))


_paths = DeliveryPaths.resolve(delivery_dir=DELIVERY)
_toolchain_available = _paths.lean_exe.exists() and (_paths.repl_dir / ".lake" / "build" / "bin" / "repl.exe").exists()


@pytest.mark.skipif(not _toolchain_available or os.environ.get("TACTIC_TRACE_SKIP_LIVE") == "1",
                    reason="local Lean toolchain / REPL not available")
def test_lean_files_compile_independently():
    for lean_file in sorted(LEAN_DIR.glob("*.lean")):
        result = compile_lean_file(_paths.lean_exe, lean_file, extra_env=_paths.lean_path_env())
        assert result["ok"], f"{lean_file.name} failed: {result['stderr']}\n{result['stdout']}"


@pytest.mark.skipif(not _toolchain_available or os.environ.get("TACTIC_TRACE_SKIP_LIVE") == "1",
                    reason="local Lean toolchain / REPL not available")
def test_live_repl_goal_only_and_traced_rollback():
    code = (LEAN_DIR / "Equivalence.lean").read_text(encoding="utf-8")
    repl_code = strip_hash_commands(code)
    with LeanTraceRunner(_paths) as runner:
        goal = runner.goal_only(repl_code)
        assert goal.valid, goal.errors

        raw, env_id = runner.traced(repl_code)
        batch = analyze_batch(repl_code, raw, sample_id="Equivalence-live", source_file="Equivalence.lean")
        report = batch.reports["isEven_reverse"]
        assert report.outcome == "rollback"
        assert report.committed_branch_id == "arm1"

        view = runner.replay_failed_arm(repl_code, report, "arm0", env_id)
        assert view is not None and view["failure"]
        replay_text = "\n".join(m.get("data", "") for m in view["all_messages"])
        assert "parity_bridge" in replay_text
