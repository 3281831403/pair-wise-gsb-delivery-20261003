from .server import Server
from .expr import Site, TacticHave
from .branch import (
    BranchExplorer,
    CombineStatus,
)
import unittest


def existential_conjunction(server: Server, expr: str):
    """
    Reduce an existential conjunction to the witness goal plus two property
    goals. Returns the split state with three goals: left property, right
    property, witness. The two property goals both depend on the shared
    witness.
    """
    root = server.goal_start(expr)
    split = server.goal_tactic(root, "apply Exists.intro")
    return server.goal_tactic(split, "apply And.intro", site=Site(goal_id=0))


class TestBranchExplorer(unittest.TestCase):

    def setUp(self):
        self.server = Server(options={"printDependentMVars": True})
        self.explorer = BranchExplorer(self.server)

    # ------------------------------------------------------------------
    # Shared-unknown detection
    # ------------------------------------------------------------------
    def test_shared_unknown_detected(self):
        split = existential_conjunction(
            self.server, "∃ (w : Nat), w ≤ 3 ∧ w ≥ 1")
        handle = self.explorer.open_split(split)
        shared = self.explorer._checkpoints[handle].shared
        # Exactly one shared unknown: the witness goal (index 2).
        self.assertEqual(shared, {split.goals[2].id})

    def test_no_shared_unknown_for_independent_subgoals(self):
        root = self.server.goal_start("True ∧ True")
        split = self.server.goal_tactic(root, "apply And.intro")
        handle = self.explorer.open_split(split)
        self.assertEqual(self.explorer._checkpoints[handle].shared, set())

    def test_enables_dependent_mvar_option_by_itself(self):
        # A server created without printDependentMVars still gets correct
        # shared-unknown detection because the explorer enables the option.
        plain_server = Server()
        explorer = BranchExplorer(plain_server)
        self.assertTrue(plain_server.options["printDependentMVars"])
        root = plain_server.goal_start("∃ (w : Nat), w ≤ 3 ∧ w ≥ 1")
        split = plain_server.goal_tactic(root, "apply Exists.intro")
        split = plain_server.goal_tactic(
            split, "apply And.intro", site=Site(goal_id=0))
        handle = explorer.open_split(split)
        self.assertEqual(
            explorer._checkpoints[handle].shared, {split.goals[2].id})

    # ------------------------------------------------------------------
    # Success exercise: a common witness closes both branches
    # ------------------------------------------------------------------
    def _success_split(self):
        split = existential_conjunction(
            self.server, "∃ (w : Nat), w ≤ 3 ∧ w ≥ 1")
        handle = self.explorer.open_split(split)
        # Branch 0 fully solves with witness 2.
        self.explorer.advance(handle, 0, "exact 2", site=Site(goal_id=2))
        self.explorer.advance(handle, 0, "decide", site=Site(goal_id=0))
        self.explorer.advance(handle, 0, "decide", site=Site(goal_id=0))
        # Branch 1 independently closes the right conjunct with witness 2.
        self.explorer.advance(handle, 1, "exact 2", site=Site(goal_id=2))
        self.explorer.advance(handle, 1, "decide", site=Site(goal_id=1))
        return handle

    def test_combine_success(self):
        handle = self._success_split()
        result = self.explorer.combine(handle, 0, 1)
        self.assertEqual(result.status, CombineStatus.CONTINUES)
        self.assertTrue(result.is_solved)
        self.assertEqual(result.constraints, [])
        self.assertTrue(all(not a.open and a.witness == "2"
                            for a in result.assignments))
        self.assertIsNone(result.conflict)

    def test_combine_success_symmetric(self):
        handle = self._success_split()
        forward = self.explorer.combine(handle, 0, 1)
        backward = self.explorer.combine(handle, 1, 0)
        self.assertEqual(forward.status, backward.status)
        self.assertTrue(forward.is_solved and backward.is_solved)

    def test_success_completed_with_auxiliary_lemma(self):
        # Build the success split but leave the right conjunct open, then add
        # an auxiliary lemma and finish through it.
        self.server.env_add(
            name="branch_ge_helper",
            levels=[],
            t="2 ≥ 1",
            v="of_decide_eq_true rfl",
        )
        split = existential_conjunction(
            self.server, "∃ (w : Nat), w ≤ 3 ∧ w ≥ 1")
        handle = self.explorer.open_split(split)
        state = self.explorer.advance(handle, 0, "exact 2", site=Site(goal_id=2))
        state = self.explorer.advance(handle, 0, "decide", site=Site(goal_id=0))
        self.assertFalse(state.is_solved)
        state = self.explorer.complete(handle, 0, [
            TacticHave(branch="2 ≥ 1", binder_name="hlp"),
            "exact branch_ge_helper",
            "exact hlp",
        ])
        self.assertTrue(state.is_solved)
        self.assertIn("Exists.intro 2", self.server.goal_root(state))

    # ------------------------------------------------------------------
    # Failure exercise: each side holds alone, never together
    # ------------------------------------------------------------------
    def _failure_split(self):
        split = existential_conjunction(
            self.server, "∃ (w : Nat), w ≤ 1 ∧ w ≥ 3")
        handle = self.explorer.open_split(split)
        # Branch 0: witness 0 closes the left conjunct.
        self.explorer.advance(handle, 0, "exact 0", site=Site(goal_id=2))
        self.explorer.advance(handle, 0, "decide", site=Site(goal_id=0))
        # Branch 1: witness 3 closes the right conjunct.
        self.explorer.advance(handle, 1, "exact 3", site=Site(goal_id=2))
        self.explorer.advance(handle, 1, "decide", site=Site(goal_id=1))
        return handle, split

    def test_combine_conflict(self):
        handle, _ = self._failure_split()
        result = self.explorer.combine(handle, 0, 1)
        self.assertEqual(result.status, CombineStatus.CONFLICT)
        self.assertIsNone(result.state)
        self.assertFalse(result.is_solved)
        self.assertIsNotNone(result.conflict)
        witnesses = {a.witness for a in result.assignments}
        self.assertEqual(witnesses, {"0", "3"})

    def test_combine_conflict_symmetric(self):
        handle, _ = self._failure_split()
        forward = self.explorer.combine(handle, 0, 1)
        backward = self.explorer.combine(handle, 1, 0)
        self.assertEqual(forward.status, CombineStatus.CONFLICT)
        self.assertEqual(backward.status, CombineStatus.CONFLICT)
        self.assertIsNone(forward.state)
        self.assertIsNone(backward.state)

    def test_conflict_preserves_original_branches(self):
        handle, split = self._failure_split()
        self.explorer.combine(handle, 0, 1)
        # The recorded branches survive and still carry their own open goals.
        branch_zero = self.explorer.branch(handle, 0)
        branch_three = self.explorer.branch(handle, 1)
        self.assertEqual([g.target for g in branch_zero.goals], ["0 ≥ 3"])
        self.assertEqual([g.target for g in branch_three.goals], ["3 ≤ 1"])

        # The same original split can still seed a fresh, correct attempt:
        # here the witness is left undetermined and both property goals are
        # discharged together once a consistent witness is supplied.
        fresh = self.explorer.advance(
            handle, 2, "exact 0", site=Site(goal_id=2), seed=split)
        self.assertEqual([g.target for g in fresh.goals],
                         ["0 ≤ 1", "0 ≥ 3"])

    def test_original_branch_recombines_on_satisfiable_exercise(self):
        # On the satisfiable exercise, a conflict produced by a wrong witness
        # must not poison the branch: redoing the branch with the correct
        # witness yields a real, goal-free success.
        split = existential_conjunction(
            self.server, "∃ (w : Nat), w ≤ 3 ∧ w ≥ 1")
        handle = self.explorer.open_split(split)
        # A wrong-witness branch (witness 5) and a correct one (witness 2).
        self.explorer.advance(handle, 0, "exact 5", site=Site(goal_id=2))
        self.explorer.advance(handle, 1, "exact 2", site=Site(goal_id=2))
        self.explorer.advance(handle, 1, "decide", site=Site(goal_id=0))
        self.explorer.advance(handle, 1, "decide", site=Site(goal_id=0))
        clashing = self.explorer.combine(handle, 0, 1)
        self.assertEqual(clashing.status, CombineStatus.CONFLICT)

        # Re-grow branch 0 from the original split using the correct witness 2.
        fixed = self.explorer.advance(
            handle, 0, "exact 2", site=Site(goal_id=2), seed=split)
        fixed = self.explorer.advance(handle, 0, "decide", site=Site(goal_id=0))
        fixed = self.explorer.advance(handle, 0, "decide", site=Site(goal_id=0))
        self.assertTrue(fixed.is_solved)
        repaired = self.explorer.combine(handle, 0, 1)
        self.assertEqual(repaired.status, CombineStatus.CONTINUES)
        self.assertTrue(repaired.is_solved)

    # ------------------------------------------------------------------
    # Constrained outcome: an explicit, still-open condition is returned
    # ------------------------------------------------------------------
    def test_combine_constrained_exposes_condition(self):
        split = existential_conjunction(
            self.server, "∃ (w : Nat), w ≤ 3 ∧ w ≥ 1")
        handle = self.explorer.open_split(split)
        # Both branches pick the same witness but neither closes everything.
        self.explorer.advance(handle, 0, "exact 2", site=Site(goal_id=2))
        self.explorer.advance(handle, 0, "decide", site=Site(goal_id=0))
        self.explorer.advance(handle, 1, "exact 2", site=Site(goal_id=2))
        result = self.explorer.combine(handle, 0, 1)
        self.assertEqual(result.status, CombineStatus.CONSTRAINED)
        self.assertFalse(result.is_solved)
        targets = {g.target for g in result.constraints}
        self.assertEqual(targets, {"2 ≥ 1", "2 ≤ 3"})
        # It must not look like a both-branches-finished summary.
        self.assertFalse(result.state.is_solved)

    # ------------------------------------------------------------------
    # Ordinary subgoals without a shared unknown keep working
    # ------------------------------------------------------------------
    def test_ordinary_independent_subgoals(self):
        root = self.server.goal_start("True ∧ True")
        split = self.server.goal_tactic(root, "apply And.intro")
        handle = self.explorer.open_split(split)
        self.explorer.advance(handle, 0, "exact trivial", site=Site(goal_id=0))
        self.explorer.advance(handle, 1, "exact trivial", site=Site(goal_id=1))
        result = self.explorer.combine(handle, 0, 1)
        # Neither branch alone solves the conjunction: the remaining goals are
        # reported as an explicit constraint rather than a false success.
        self.assertEqual(result.status, CombineStatus.CONSTRAINED)
        self.assertEqual(len(result.constraints), 2)
        # Completing one branch's residual then re-combining succeeds.
        self.explorer.complete(handle, 0, ["exact trivial"])
        finished = self.explorer.combine(handle, 0, 1)
        self.assertEqual(finished.status, CombineStatus.CONTINUES)
        self.assertTrue(finished.is_solved)

    # ------------------------------------------------------------------
    # Checkpoint budget
    # ------------------------------------------------------------------
    def test_checkpoint_budget_is_bounded(self):
        explorer = BranchExplorer(self.server, max_checkpoints=2)
        for _ in range(4):
            state = self.server.goal_start("True ∧ True")
            state = self.server.goal_tactic(state, "apply And.intro")
            explorer.open_split(state)
        self.assertEqual(explorer.n_checkpoints, 2)
        # Evicted states are queued for kernel garbage collection.
        self.assertTrue(self.server.to_remove_goal_states)
        self.server.gc()
        self.assertEqual(self.server.to_remove_goal_states, [])

    def test_invalid_checkpoint_bound(self):
        with self.assertRaises(ValueError):
            BranchExplorer(self.server, max_checkpoints=0)

    def test_reset_branch_returns_to_split(self):
        split = existential_conjunction(
            self.server, "∃ (w : Nat), w ≤ 3 ∧ w ≥ 1")
        handle = self.explorer.open_split(split)
        grown = self.explorer.advance(handle, 0, "exact 2", site=Site(goal_id=2))
        self.assertEqual(len(grown.goals), 2)
        restarted = self.explorer.reset_branch(handle, 0)
        self.assertEqual(len(restarted.goals), 3)
        # The reset branch can be advanced again from the original split.
        again = self.explorer.advance(handle, 0, "exact 2", site=Site(goal_id=2))
        self.assertEqual([g.target for g in again.goals],
                         ["2 ≤ 3", "2 ≥ 1"])

    def test_unknown_branch_label_raises(self):
        split = existential_conjunction(
            self.server, "∃ (w : Nat), w ≤ 3 ∧ w ≥ 1")
        handle = self.explorer.open_split(split)
        with self.assertRaises(KeyError):
            self.explorer.branch(handle, 7)


if __name__ == "__main__":
    unittest.main()
