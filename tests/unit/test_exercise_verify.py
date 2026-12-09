"""Tests for re-confirming closed evidence with a real Lean process."""

import shutil

import pytest

from leanclient.exercise import (
    GoalKey,
    LeanVerificationError,
    LeanVerifier,
    ResolutionStatus,
    ResolvedEvidence,
)


LEAN_AVAILABLE = shutil.which("lean") is not None
requires_lean = pytest.mark.skipif(
    not LEAN_AVAILABLE, reason="lean executable not on PATH"
)

def _solved(goal: GoalKey, name: str) -> ResolvedEvidence:
    return ResolvedEvidence(
        goal=goal,
        status=ResolutionStatus.SOLVED,
        evidence=name,
        dependency_path=(),
        steps_used=1,
    )


def _failed(goal: GoalKey) -> ResolvedEvidence:
    return ResolvedEvidence(
        goal=goal,
        status=ResolutionStatus.NO_INSTANCE,
        evidence=None,
        dependency_path=(),
        steps_used=0,
    )


@pytest.mark.unit
def test_missing_lean_executable_raises():
    with pytest.raises(LeanVerificationError):
        LeanVerifier(lean_executable="definitely-not-a-real-lean")


@pytest.mark.unit
def test_verifying_unclosed_evidence_is_rejected_upfront():
    if not LEAN_AVAILABLE:
        pytest.skip("lean executable not on PATH")
    verifier = LeanVerifier()
    with pytest.raises(LeanVerificationError):
        verifier.confirm_self_contained(_failed(GoalKey.of("Solve", ["7"])))


@pytest.mark.unit
@requires_lean
def test_self_contained_closed_evidence_is_confirmed_by_lean(workdir_factory):
    verifier = LeanVerifier()
    evidence = _solved(GoalKey.of("Solve", ["4"]), "instFour")
    result = verifier.confirm_self_contained(
        evidence, workdir=workdir_factory()
    )

    assert result.confirmed
    assert result.goal == GoalKey.of("Solve", ["4"])
    assert "inferInstance" in result.lean_source


@pytest.mark.unit
@requires_lean
def test_prelude_confirmation_uses_real_exercise_declarations(workdir_factory):
    verifier = LeanVerifier()
    prelude = "\n".join(
        [
            "class Solve (n : Nat) : Type",
            "instance instSeven : Solve 7 := ⟨⟩",
        ]
    )
    evidence = _solved(GoalKey.of("Solve", ["7"]), "instSeven")
    result = verifier.confirm(
        evidence, prelude=prelude, workdir=workdir_factory()
    )
    assert result.confirmed


@pytest.mark.unit
@requires_lean
def test_lean_rejects_evidence_for_a_goal_without_instance(workdir_factory):
    verifier = LeanVerifier()
    prelude = "class Solve (n : Nat) : Type\n"
    # The engine claims closure, but the supplied Lean prelude has no instance,
    # so the independent re-check must reject the false solvable state.
    bogus = _solved(GoalKey.of("Solve", ["9"]), "instNine")
    result = verifier.confirm(
        bogus, prelude=prelude, workdir=workdir_factory()
    )
    assert result.rejected
    assert "error" in (result.stderr + result.stdout)
