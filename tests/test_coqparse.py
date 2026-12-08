from coqexercise.coqparse import parse_goals, states_equal


SINGLE_GOAL = """1 goal

  A : Type
  l : list A
  H : l <> []
  ============================
  0 < length l
"""

TWO_GOALS = """2 goals

  A : Type
  H : [] <> []
  ============================
  0 < length []

goal 2 is:
 0 < length (h :: t)
"""

NO_MORE_GOALS = "No more goals."

COMPACT_FOCUSED = """This subproof is complete, but there are some unfocused goals.
Focus next goal with bullet -.

1 goal

goal 1 is:
 0 < length (h :: t)
"""


def test_parse_single_goal_context_and_conclusion():
    state = parse_goals(SINGLE_GOAL)
    assert state.goal_count == 1
    assert len(state.goals) == 1
    focused = state.focused
    assert focused.hypothesis_names() == ["A", "l", "H"]
    assert "H : l <> []" in focused.context
    assert focused.conclusion == "0 < length l"
    assert state.contains_hypothesis("H")


def test_parse_two_goals_summary():
    state = parse_goals(TWO_GOALS)
    assert state.goal_count == 2
    assert [goal.index for goal in state.goals] == [1, 2]
    assert state.goals[0].conclusion == "0 < length []"
    assert state.goals[1].conclusion == "0 < length (h :: t)"
    assert state.goals[0].has_hypothesis("H")


def test_parse_no_more_goals():
    state = parse_goals(NO_MORE_GOALS)
    assert state.goal_count == 0
    assert state.goals == []
    assert state.active


def test_parse_compact_bullet_summary_has_one_goal():
    state = parse_goals(COMPACT_FOCUSED)
    assert state.goal_count == 1
    assert len(state.goals) == 1
    assert state.goals[0].conclusion == "0 < length (h :: t)"


def test_equality_ignores_whitespace_and_wrapping():
    wrapped = SINGLE_GOAL.replace("0 < length l", "0 <\n  length l")
    assert states_equal(parse_goals(SINGLE_GOAL), parse_goals(wrapped))
    assert not states_equal(parse_goals(SINGLE_GOAL), parse_goals(TWO_GOALS))
    assert not states_equal(parse_goals(SINGLE_GOAL), parse_goals(NO_MORE_GOALS))


def test_temp_hypothesis_detection():
    drifted = SINGLE_GOAL.replace(
        "  H : l <> []\n",
        "  H : l <> []\n"
        "  temp_aux : forall (X : Type) (xs : list X), xs <> [] -> True\n",
    )
    state = parse_goals(drifted)
    assert state.contains_hypothesis("temp_aux")
    assert "temp_aux" in state.focused.hypothesis_names()
