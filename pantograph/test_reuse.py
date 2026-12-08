from .server import Server
from .reuse import (
    ComparisonBudget,
    GoalReuseAnalyzer,
    ReuseCandidate,
    ReuseStatus,
)

import unittest


class TestGoalReuse(unittest.TestCase):
    def setUp(self):
        self.server = Server()

    def tearDown(self):
        self.server._close()

    def candidate(self, theorem, intros, proof, server=None):
        server = server or self.server
        state0 = server.goal_start(theorem)
        state1 = server.goal_tactic(state0, tactic=intros)
        self.assertEqual(len(state1.goals), 1)
        return ReuseCandidate(state1, state1.goals[0], proof=proof)

    def test_directed_reuse_with_extra_local_hypothesis(self):
        # The general lemma uses only the generic membership fact.  The local
        # lemma additionally assumes the final union membership and its one
        # line proof consumes that assumption.
        general = self.candidate(
            "forall (α : Type) (s : α -> Prop) (x : α), s x -> s x ∨ s x",
            "intro α s x h",
            "Or.inl h",
        )
        local = self.candidate(
            "forall (α : Type) (s : α -> Prop) (x : α), "
            "s x -> s x ∨ s x -> s x ∨ s x",
            "intro α s x h h2",
            "h2",
        )

        report = self.server.goal_compare(general, local)
        self.assertEqual(report.forward.status, ReuseStatus.REUSABLE)
        self.assertTrue(report.forward.target_closed)
        self.assertTrue(report.forward.declaration_unchanged)
        self.assertEqual(report.forward.extra_premise_names, ("h2",))
        self.assertEqual(
            report.forward.premises_in_declaration[0].name, "h2"
        )
        self.assertEqual(report.forward.missing_premises, ())
        self.assertIsNotNone(report.forward.root)
        self.assertTrue(report.forward.whole_state_closed)
        self.assertEqual(report.reusable_direction.value, "forward")

        # The local lemma's proof uses its extra premise, so the reverse
        # direction would have to strengthen the general declaration.
        self.assertEqual(report.reverse.status, ReuseStatus.NOT_REUSABLE)
        self.assertEqual(report.reverse.missing_premise_names, ("h2",))
        self.assertEqual(
            report.reverse.premises_that_would_be_added[0].name, "h2"
        )
        self.assertFalse(report.reverse.target_closed)
        self.assertIsNotNone(
            self.server.goal_root(report.forward.closed_state)
        )

        # Neither original branch was written into.
        self.assertEqual(len(general.state.goals), 1)
        self.assertEqual(len(local.state.goals), 1)
        solved = self.server.goal_tactic(
            general.state, tactic="exact Or.inl h"
        )
        self.assertTrue(solved.is_solved)
        solved_local = self.server.goal_tactic(
            local.state, tactic="exact h2"
        )
        self.assertTrue(solved_local.is_solved)

    def test_alpha_renaming_does_not_create_extra_premises(self):
        left = self.candidate(
            "forall (p q : Prop), p -> p ∨ q",
            "intro p q h",
            "Or.inl h",
        )
        right = self.candidate(
            "forall (a b : Prop), a -> a ∨ b",
            "intro a b k",
            "Or.inl k",
        )

        report = self.server.goal_compare(left, right)
        self.assertEqual(report.forward.status, ReuseStatus.REUSABLE)
        self.assertEqual(report.reverse.status, ReuseStatus.REUSABLE)
        self.assertEqual(report.forward.extra_premises, ())
        self.assertEqual(report.reverse.extra_premises, ())
        self.assertEqual(report.forward.missing_premises, ())
        self.assertEqual(report.reverse.missing_premises, ())

    def test_unknown_parameter_is_not_a_confirmed_rejection(self):
        unknown_state0 = self.server.goal_start(
            "exists (n : Nat), n + 1 = 2"
        )
        unknown_state1 = self.server.goal_tactic(
            unknown_state0, tactic="apply Exists.intro"
        )
        unknown_goal = next(
            goal for goal in unknown_state1.goals if "?" in goal.target
        )
        unknown = ReuseCandidate(unknown_state1, unknown_goal)

        target_state0 = self.server.goal_start(
            "exists (n : Nat), n + 1 = 2"
        )
        target_state1 = self.server.goal_tactic(
            target_state0, tactic="apply Exists.intro"
        )
        target_goal = next(
            goal for goal in target_state1.goals if "?" in goal.target
        )
        target = ReuseCandidate(target_state1, target_goal)

        result = self.server.goal_reuse(unknown, target)
        self.assertEqual(result.status, ReuseStatus.UNDECIDED)
        self.assertFalse(result.closed)

        # A plain mismatch is a decided rejection, not an unknown result.
        general = self.candidate(
            "forall (p q : Prop), p -> p ∨ q",
            "intro p q h",
            "Or.inl h",
        )
        other = self.candidate(
            "forall (p q : Prop), p -> q",
            "intro p q h",
            "h",
        )
        mismatch = self.server.goal_reuse(general, other)
        self.assertEqual(mismatch.status, ReuseStatus.NOT_REUSABLE)

    def test_budget_failure_keeps_session_usable(self):
        general = self.candidate(
            "forall (p q : Prop), p -> p ∨ q",
            "intro p q h",
            "Or.inl h",
        )
        target = self.candidate(
            "forall (p q : Prop), p -> q -> p ∨ q",
            "intro p q h h2",
            "Or.inr h2",
        )
        result = self.server.goal_reuse(
            general,
            target,
            budget=ComparisonBudget(max_steps=0, timeout_ms=0),
        )
        self.assertEqual(result.status, ReuseStatus.BUDGET_EXHAUSTED)
        self.assertFalse(result.closed)
        solved = self.server.goal_tactic(
            general.state, tactic="exact Or.inl h"
        )
        self.assertTrue(solved.is_solved)

    def test_batch_releases_temporary_states(self):
        general = self.candidate(
            "forall (p q : Prop), p -> p ∨ q",
            "intro p q h",
            "Or.inl h",
        )
        local = self.candidate(
            "forall (p q : Prop), p -> q -> p ∨ q",
            "intro p q h h2",
            "Or.inr h2",
        )
        analyzer = GoalReuseAnalyzer(self.server)
        before = self.server.run("stat", {})["nGoals"]
        reports = analyzer.batch_compare(
            [(general, local)] * 12,
            keep_closed=False,
        )
        self.assertEqual(len(reports), 12)
        after = self.server.run("stat", {})["nGoals"]
        self.assertLessEqual(after, before + 2)


if __name__ == "__main__":
    unittest.main()
