"""End-to-end scenarios for the indexed type-class exercise tool.

These cover the three exercises that share one type constructor with
different indices: a mutual cycle on indices four/seven, a directly solvable
index, and an index seven that is only solvable through a local override.
"""

import shutil

import pytest

from leanclient.exercise import (
    ExerciseRound,
    GoalKey,
    InstanceCandidate,
    LeanVerifier,
    ResolutionStatus,
    Resolver,
)


SOLVE = "Solve"
FOUR = GoalKey.of(SOLVE, ["4"])
SEVEN = GoalKey.of(SOLVE, ["7"])
THREE = GoalKey.of(SOLVE, ["3"])

LEAN_AVAILABLE = shutil.which("lean") is not None
requires_lean = pytest.mark.skipif(
    not LEAN_AVAILABLE, reason="lean executable not on PATH"
)


def _build_resolver() -> Resolver:
    resolver = Resolver()
    resolver.add_global(
        InstanceCandidate(
            name="instFour",
            head_name=SOLVE,
            head_indices=("4",),
            premises=(SEVEN,),
        )
    )
    resolver.add_global(
        InstanceCandidate(
            name="instSeven",
            head_name=SOLVE,
            head_indices=("7",),
            premises=(FOUR,),
        )
    )
    resolver.add_global(
        InstanceCandidate(
            name="instThree",
            head_name=SOLVE,
            head_indices=("3",),
        )
    )
    return resolver


@pytest.mark.unit
def test_three_scenarios_follow_distinct_real_paths():
    resolver = _build_resolver()
    round_ = ExerciseRound(resolver=resolver)

    four = round_.run_step("index-four", FOUR)
    seven = round_.run_step("index-seven", SEVEN)
    three = round_.run_step("index-three", THREE)

    assert four.status is ResolutionStatus.PREMISE_MISMATCH
    assert four.revisited_goal == FOUR
    assert seven.status is ResolutionStatus.PREMISE_MISMATCH
    assert seven.revisited_goal == SEVEN
    assert three.status is ResolutionStatus.SOLVED
    assert three.evidence.evidence == "instThree"

    # Each step reports only the parameterised goal it actually reached.
    assert {step.evidence.goal for step in round_.results()} == {
        FOUR,
        SEVEN,
        THREE,
    }


@pytest.mark.unit
def test_local_only_seven_becomes_solvable_inside_scope():
    resolver = _build_resolver()

    # Without a local declaration, index seven is trapped in the cycle.
    assert resolver.resolve(SEVEN).status is ResolutionStatus.PREMISE_MISMATCH

    resolver.enter_scope()
    resolver.add_local(
        InstanceCandidate(
            name="instSevenLocal",
            head_name=SOLVE,
            head_indices=("7",),
            priority=1000,
        )
    )
    local_result = resolver.resolve(SEVEN)
    assert local_result.status is ResolutionStatus.SOLVED
    assert local_result.evidence == "instSevenLocal"
    resolver.exit_scope()

    # The historical local proof stays available for the exact goal, but a
    # different goal must not inherit the solvable state.
    assert resolver.closed_evidence(SEVEN).evidence == "instSevenLocal"
    other = GoalKey.of(SOLVE, ["8"])
    assert resolver.resolve(other).status is ResolutionStatus.NO_INSTANCE


@pytest.mark.unit
@requires_lean
def test_closed_evidence_from_local_override_is_reconfirmed_by_lean(
    workdir_factory,
):
    resolver = _build_resolver()
    resolver.enter_scope()
    resolver.add_local(
        InstanceCandidate(
            name="instSevenLocal",
            head_name=SOLVE,
            head_indices=("7",),
            priority=1000,
        )
    )
    evidence = resolver.resolve(SEVEN)
    assert evidence.is_solved

    prelude = "\n".join(
        [
            "class Solve (n : Nat) : Type",
            "local instance instSevenLocal : Solve 7 := ⟨⟩",
        ]
    )
    verifier = LeanVerifier()
    verdict = verifier.confirm(
        evidence, prelude=prelude, workdir=workdir_factory()
    )
    assert verdict.confirmed


@pytest.mark.unit
def test_failed_branch_carries_complete_necessary_dependencies():
    resolver = _build_resolver()
    result = resolver.resolve(FOUR)
    dependencies = result.necessary_dependencies()
    # The branch necessarily depended on index seven before returning to four.
    assert SEVEN in dependencies
    assert FOUR in dependencies
    # An unrelated index is never pulled into the cycle explanation.
    assert THREE not in dependencies
