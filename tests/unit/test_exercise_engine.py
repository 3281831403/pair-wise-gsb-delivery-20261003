"""Unit tests for the indexed type-class resolution explainer.

The scenarios mirror three Lean exercise steps that share one type
constructor (``Solve``) but use different indices, including a mutual
instance cycle on indices four and seven, a directly closed index, and a
local-only override of index seven.
"""

import pytest

from leanclient.exercise import (
    ExerciseRound,
    GoalKey,
    InstanceCandidate,
    ResolutionBudget,
    ResolutionStatus,
    Resolver,
)


SOLVE = "Solve"
GOAL_4 = GoalKey.of(SOLVE, ["4"])
GOAL_7 = GoalKey.of(SOLVE, ["7"])
GOAL_3 = GoalKey.of(SOLVE, ["3"])
GOAL_9 = GoalKey.of(SOLVE, ["9"])


def _cyclic_graph() -> Resolver:
    resolver = Resolver()
    # Same instance-head family, different indices, premises point at each
    # other so the only possible path is a dependency cycle.
    resolver.add_global(
        InstanceCandidate(
            name="instFour",
            head_name=SOLVE,
            head_indices=("4",),
            premises=(GOAL_7,),
        )
    )
    resolver.add_global(
        InstanceCandidate(
            name="instSeven",
            head_name=SOLVE,
            head_indices=("7",),
            premises=(GOAL_4,),
        )
    )
    return resolver


@pytest.mark.unit
def test_goal_keys_sharing_name_are_distinct():
    assert GOAL_4 != GOAL_7
    assert GoalKey.of(SOLVE, ["4"]) == GOAL_4
    assert hash(GOAL_4) != hash(GOAL_7)


@pytest.mark.unit
def test_mutual_instances_report_cycle_with_necessary_dependencies():
    resolver = _cyclic_graph()
    result = resolver.resolve(GOAL_4)

    assert result.status is ResolutionStatus.PREMISE_MISMATCH
    assert result.evidence is None
    assert result.revisited_goal == GOAL_4
    dependencies = result.necessary_dependencies()
    # The failing branch necessarily travelled through index seven and back.
    assert GOAL_7 in dependencies
    assert GOAL_4 in dependencies


@pytest.mark.unit
def test_cycle_on_four_does_not_fail_seven_step_as_same_goal():
    resolver = _cyclic_graph()
    round_ = ExerciseRound(resolver=resolver)
    step_four = round_.run_step("index-four", GOAL_4)
    step_seven = round_.run_step("index-seven", GOAL_7)

    assert step_four.status is ResolutionStatus.PREMISE_MISMATCH
    # The seven step reports its own parameterised goal, never goal four.
    assert step_seven.revisited_goal == GOAL_7
    assert step_seven.evidence.goal == GOAL_7
    assert step_four.evidence.goal == GOAL_4


@pytest.mark.unit
def test_unrelated_same_name_visit_is_not_a_cycle():
    resolver = _cyclic_graph()
    # An unrelated index with a directly closing candidate.
    resolver.add_global(
        InstanceCandidate(
            name="instNine",
            head_name=SOLVE,
            head_indices=("9",),
            premises=(),
        )
    )
    result = resolver.resolve(GOAL_9)
    assert result.status is ResolutionStatus.SOLVED
    assert result.evidence == "instNine"
    assert result.revisited_goal is None


@pytest.mark.unit
def test_direct_candidate_closes_and_is_cached_by_exact_goal():
    resolver = Resolver()
    resolver.add_global(
        InstanceCandidate(
            name="instThree",
            head_name=SOLVE,
            head_indices=("3",),
            premises=(),
        )
    )
    first = resolver.resolve(GOAL_3)
    assert first.is_solved
    assert first.evidence == "instThree"

    cached = resolver.closed_evidence(GOAL_3)
    assert cached is first
    # A same-name different-index goal must not borrow the cached evidence.
    assert resolver.closed_evidence(GOAL_4) is None


@pytest.mark.unit
def test_premise_chain_closes_via_deep_candidate():
    resolver = Resolver()
    resolver.add_global(
        InstanceCandidate(
            name="instThree",
            head_name=SOLVE,
            head_indices=("3",),
        )
    )
    resolver.add_global(
        InstanceCandidate(
            name="instFour",
            head_name=SOLVE,
            head_indices=("4",),
            premises=(GOAL_3,),
        )
    )
    result = resolver.resolve(GOAL_4)
    assert result.status is ResolutionStatus.SOLVED
    assert result.evidence == "instFour"
    edge_targets = [edge.premise for edge in result.dependency_path]
    assert GOAL_3 in edge_targets


@pytest.mark.unit
def test_no_instance_is_distinct_from_premise_mismatch():
    resolver = Resolver()
    missing = resolver.resolve(GOAL_9)
    assert missing.status is ResolutionStatus.NO_INSTANCE

    resolver.add_global(
        InstanceCandidate(
            name="instNine",
            head_name=SOLVE,
            head_indices=("9",),
            premises=(GoalKey.of(SOLVE, ["1"]),),
        )
    )
    mismatch = resolver.resolve(GOAL_9)
    assert mismatch.status is ResolutionStatus.PREMISE_MISMATCH


@pytest.mark.unit
def test_step_budget_is_exhausted_before_a_conclusion():
    resolver = _cyclic_graph()
    resolver._budget = ResolutionBudget(max_steps=1, max_depth=8)
    result = resolver.resolve(GOAL_4)
    assert result.status is ResolutionStatus.BUDGET_EXHAUSTED
    assert result.steps_used >= 1


@pytest.mark.unit
def test_depth_budget_is_exhausted_for_unfolding_chain():
    resolver = Resolver(ResolutionBudget(max_steps=1000, max_depth=3))
    previous = GOAL_3
    resolver.add_global(
        InstanceCandidate(
            name="instThree",
            head_name=SOLVE,
            head_indices=("3",),
        )
    )
    for index in range(4, 12):
        goal = GoalKey.of(SOLVE, [str(index)])
        resolver.add_global(
            InstanceCandidate(
                name=f"inst{index}",
                head_name=SOLVE,
                head_indices=(str(index),),
                premises=(previous,),
            )
        )
        previous = goal
    result = resolver.resolve(previous)
    assert result.status is ResolutionStatus.BUDGET_EXHAUSTED


@pytest.mark.unit
def test_local_override_wins_and_disappears_on_scope_exit():
    resolver = Resolver()
    resolver.add_global(
        InstanceCandidate(
            name="instSevenGlobal",
            head_name=SOLVE,
            head_indices=("7",),
            priority=50,
        )
    )

    resolver.enter_scope()
    resolver.add_local(
        InstanceCandidate(
            name="instSevenLocal",
            head_name=SOLVE,
            head_indices=("7",),
            priority=200,
        )
    )
    inside = resolver.resolve(GOAL_7)
    assert inside.evidence == "instSevenLocal"
    assert "local" in inside.detail

    # Historical evidence remains queryable for the exact goal it proved.
    assert resolver.closed_evidence(GOAL_7) is inside
    resolver.exit_scope()

    # After exit the local candidate cannot create a false solvable state:
    # a fresh goal with no global candidate must be unsolved.
    fresh = GoalKey.of(SOLVE, ["8"])
    assert resolver.resolve(fresh).status is ResolutionStatus.NO_INSTANCE
    # The global low-priority candidate is now the only visible one.
    visible = resolver.candidates_for(GOAL_7)
    assert [candidate.name for candidate in visible] == ["instSevenGlobal"]


@pytest.mark.unit
def test_priority_ordering_tries_higher_priority_first():
    resolver = Resolver()
    resolver.add_global(
        InstanceCandidate(
            name="low",
            head_name=SOLVE,
            head_indices=("4",),
            premises=(GOAL_9,),
            priority=10,
        )
    )
    resolver.add_global(
        InstanceCandidate(
            name="high",
            head_name=SOLVE,
            head_indices=("4",),
            priority=100,
        )
    )
    result = resolver.resolve(GOAL_4)
    assert result.evidence == "high"


@pytest.mark.unit
def test_round_classifies_all_four_statuses_together():
    resolver = _cyclic_graph()
    resolver.add_global(
        InstanceCandidate(
            name="instThree",
            head_name=SOLVE,
            head_indices=("3",),
        )
    )
    round_ = ExerciseRound(resolver=resolver)
    round_.run_step("solved", GOAL_3)
    round_.run_step("cyclic", GOAL_4)
    round_.run_step("missing", GOAL_9)

    # A long linear chain with a tight depth budget is partially explored and
    # then capped before it can either close or be disproved.
    chain_head = GoalKey.of(SOLVE, ["100"])
    previous = chain_head
    for index in range(100, 90, -1):
        next_goal = GoalKey.of(SOLVE, [str(index - 1)])
        resolver.add_global(
            InstanceCandidate(
                name=f"inst{index}",
                head_name=SOLVE,
                head_indices=(str(index),),
                premises=(next_goal,),
            )
        )
        previous = next_goal
    round_.resolver._budget = ResolutionBudget(max_steps=1000, max_depth=3)
    round_.run_step("capped", chain_head)

    statuses = round_.statuses()
    assert statuses["solved"] is ResolutionStatus.SOLVED
    assert statuses["cyclic"] is ResolutionStatus.PREMISE_MISMATCH
    assert statuses["missing"] is ResolutionStatus.NO_INSTANCE
    assert statuses["capped"] is ResolutionStatus.BUDGET_EXHAUSTED


@pytest.mark.unit
def test_budget_rejects_non_positive_limits():
    with pytest.raises(ValueError):
        ResolutionBudget(max_steps=0)
    with pytest.raises(ValueError):
        ResolutionBudget(max_depth=0)
