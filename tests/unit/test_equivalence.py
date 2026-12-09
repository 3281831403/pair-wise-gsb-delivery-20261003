"""Observation-scoped equivalence and Lean certificate replay."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from leanclient.aio import (
    BudgetExceeded,
    EquivalenceKind,
    ObservationScope,
    STUTTER,
    compare_traces,
)


def test_final_observation_is_equivalent_but_full_is_not():
    left = ["s0", "afterA", "afterAB"]
    right = ["s0", "afterB", "afterAB"]

    final = compare_traces(left, right, ObservationScope.final())
    assert final.status == EquivalenceKind.TERMINAL
    assert final.terminal_equal
    assert not final.full_equal
    assert final.scope_equal
    assert final.equivalent
    assert final.counterexample is not None
    assert final.counterexample.index == 1
    assert final.certificate is not None
    assert final.certificate.kind == EquivalenceKind.TERMINAL

    full = compare_traces(left, right, ObservationScope.full())
    assert full.status == EquivalenceKind.TERMINAL
    assert full.terminal_equal
    assert not full.full_equal
    assert not full.scope_equal
    assert not full.equivalent
    assert full.counterexample is not None


def test_full_trace_equivalence_has_a_full_certificate():
    report = compare_traces(["s0", "s1"], ["s0", "s1"])
    assert report.status == EquivalenceKind.FULL
    assert report.full_equal
    assert report.equivalent
    assert report.certificate is not None
    assert report.certificate.kind == EquivalenceKind.FULL
    assert report.counterexample is None


def test_explicit_scope_can_be_equivalent_while_terminal_differs():
    left = ["s0", "same", "endA"]
    right = ["s0", "same", "endB"]
    report = compare_traces(left, right, ObservationScope.at(1))

    assert report.status == EquivalenceKind.SCOPED
    assert report.scope_equal
    assert report.equivalent
    assert not report.terminal_equal
    assert report.certificate.kind == EquivalenceKind.SCOPED
    assert report.counterexample is not None


def test_stutter_is_visible_only_to_full_observation():
    left = ["s0", "s1", STUTTER, "s2"]
    right = ["s0", "s1", "s2"]

    scoped = compare_traces(left, right, ObservationScope.final(), allow_stutter=True)
    assert scoped.equivalent
    assert scoped.full_equal

    full = compare_traces(left, right, ObservationScope.full(), allow_stutter=False)
    assert not full.full_equal
    assert not full.equivalent


def test_narrow_and_widen_observation_contracts():
    full = ObservationScope.full()
    assert full.narrow(0).resolve(3) == (0,)
    assert full.narrow(2).resolve(3) == (2,)

    narrow = ObservationScope.at(1)
    assert narrow.widen(2).resolve(3) == (1, 2)
    assert narrow.widen(0, 2).resolve(3) == (0, 1, 2)

    with pytest.raises(ValueError):
        ObservationScope.at(1).narrow(2, length=3)


def test_observation_budget_is_explicit():
    with pytest.raises(BudgetExceeded):
        compare_traces(["a", "b", "c"], ["x", "y", "z"], request_budget=4)
    compare_traces(["a", "b", "c"], ["x", "y", "z"], request_budget=6)


def test_refining_or_expanding_the_scope_keeps_honest_verdicts():
    left = ["s0", "left-first", "final"]
    right = ["s0", "right-first", "final"]

    full = compare_traces(left, right, ObservationScope.full())
    assert full.status == EquivalenceKind.TERMINAL
    assert full.terminal_equivalent
    assert not full.equivalent
    assert full.unproven

    refined = full.refine(2)
    assert refined.status == EquivalenceKind.TERMINAL
    assert refined.equivalent
    assert refined.certified
    # The full trace is still not established; only the refined scope is.
    assert refined.unproven

    expanded = refined.expand(1)
    assert expanded.status == EquivalenceKind.TERMINAL
    assert not expanded.equivalent
    assert expanded.unproven


def test_generated_certificates_replay_in_lean(tmp_path):
    lean = shutil.which("lean")
    if lean is None:
        pytest.skip("Lean toolchain is not available")

    report = compare_traces(
        ["initial", "first-a", "final"],
        ["initial", "first-b", "final"],
        ObservationScope.final(),
    )
    assert report.certificate is not None
    assert report.counterexample is not None

    source = report.certificate.lean + "\n" + report.counterexample.lean
    path = tmp_path / "ObservationCertificate.lean"
    path.write_text(source, encoding="utf-8")
    proc = subprocess.run(
        [lean, str(path)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr


def test_two_update_exercise_is_closed_under_the_lean_kernel():
    lean = shutil.which("lean")
    if lean is None:
        pytest.skip("Lean toolchain is not available")

    path = Path(__file__).resolve().parents[1] / "data" / "observation_equivalence.lean"
    proc = subprocess.run(
        [lean, str(path)],
        cwd=path.parent,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    assert "sorryAx" not in proc.stdout
