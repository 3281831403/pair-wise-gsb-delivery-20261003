import os
import unittest
import unittest.mock

from lean_interact.compare import GoalComparator, GoalVerdict
from lean_interact.config import LeanREPLConfig
from lean_interact.interface import Command, ProofStep
from lean_interact.server import LeanServer

# When set, use a local REPL checkout (must already be built) instead of cloning one.
LOCAL_REPL = os.environ.get("LEAN_INTERACT_TEST_LOCAL_REPL")


def make_config() -> LeanREPLConfig:
    if LOCAL_REPL:
        return LeanREPLConfig(local_repl_path=LOCAL_REPL, build_repl=False)
    return LeanREPLConfig(verbose=True)


class TestGoalComparator(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.config = make_config()
        cls.server = LeanServer(cls.config)
        cls.comparator = GoalComparator(cls.server)

    @classmethod
    def tearDownClass(cls):
        cls.server.kill()

    def make_state(self, cmd: str, env: int | None = None) -> tuple[int, int]:
        """Run a command containing a single sorry and return (proof_state, env)."""
        response = self.server.run(Command(cmd=cmd, env=env))
        self.assertFalse(response.get_errors(), msg=response.get_errors())
        self.assertEqual(len(response.sorries), 1)
        return response.sorries[0].proof_state, response.env

    def test_interchangeable_up_to_hypothesis_names(self):
        """Two equation-proof branches that print identically up to hypothesis names
        are the same provable goal."""
        state_a, _ = self.make_state("theorem eq_a (a b : Nat) (h1 : a = b) (h2 : b = 3) : a = 3 := by\n  sorry")
        state_b, _ = self.make_state("theorem eq_b (a b : Nat) (hα : a = b) (hβ : b = 3) : a = 3 := by\n  sorry")

        result = self.comparator.compare(state_a, state_b)
        self.assertEqual(result.verdict, GoalVerdict.INTERCHANGEABLE)
        self.assertEqual(result.open_goals_a, [])
        self.assertEqual(result.open_goals_b, [])
        self.assertTrue(all(m.via == "alpha" for m in result.matches))
        # textually the goals differ (hypothesis names), semantically they do not
        self.assertNotEqual(result.goals_a[0].goal, result.goals_b[0].goal)
        self.assertEqual(result.goals_a[0].hash, result.goals_b[0].hash)

    def test_transitivity_lemmas_interchangeable(self):
        """The two transitivity lemmas are interchangeable even though binders are renamed."""
        state_a, _ = self.make_state(
            "theorem my_le_trans {a b c : Nat} (h1 : a ≤ b) (h2 : b ≤ c) : a ≤ c := by\n  sorry"
        )
        state_b, _ = self.make_state(
            "theorem my_le_trans' {x y z : Nat} (h1 : x ≤ y) (h2 : y ≤ z) : x ≤ z := by\n  sorry"
        )
        result = self.comparator.compare(state_a, state_b)
        self.assertEqual(result.verdict, GoalVerdict.INTERCHANGEABLE)

    def test_different_local_bindings_and_instances(self):
        """Branches that print almost the same but use different local bindings or
        implicit instances are genuinely different."""
        # different let-bound local values (used by a local hypothesis)
        state_a, _ = self.make_state(
            "theorem bind_a (n : Nat) (h : n ≤ 2) : n ≤ 4 := by\n  let x := 1\n  have hx : x = 1 := rfl\n  sorry"
        )
        state_b, _ = self.make_state(
            "theorem bind_b (n : Nat) (h : n ≤ 2) : n ≤ 4 := by\n  let x := 2\n  have hx : x = 2 := rfl\n  sorry"
        )
        result = self.comparator.compare(state_a, state_b)
        self.assertEqual(result.verdict, GoalVerdict.DIFFERENT)
        self.assertEqual(result.open_goals_a, [0])
        self.assertEqual(result.open_goals_b, [0])

        # different local instances in a natural-number order sample
        state_c, _ = self.make_state("theorem ord_a (n m : Nat) [inst : LE Nat] (h : n ≤ m) : n ≤ m := by\n  sorry")
        state_d, _ = self.make_state("theorem ord_b (n m : Nat) [inst : LT Nat] (h : n ≤ m) : n ≤ m := by\n  sorry")
        result = self.comparator.compare(state_c, state_d)
        self.assertEqual(result.verdict, GoalVerdict.DIFFERENT)

    def test_unknown_when_budget_exhausted(self):
        """With a tiny heartbeat budget, equivalence cannot be established this round."""
        state_a, _ = self.make_state("theorem slow_a : ∀ n : Nat, n + 0 = n := by\n  sorry")
        state_b, _ = self.make_state("theorem slow_b : ∀ n : Nat, n = n := by\n  sorry")

        cheap = GoalComparator(self.server, heartbeats=1)
        result = cheap.compare(state_a, state_b)
        self.assertEqual(result.verdict, GoalVerdict.UNKNOWN)
        self.assertEqual(result.open_goals_a, [0])

        # with a reasonable budget the same pair is kernel-verified as interchangeable
        result = self.comparator.compare(state_a, state_b)
        self.assertEqual(result.verdict, GoalVerdict.INTERCHANGEABLE)
        self.assertTrue(any(m.via == "kernel" for m in result.matches))

        # the session is not blocked by the expensive comparison
        response = self.server.run(Command(cmd="theorem still_alive : True := True.intro"))
        self.assertFalse(response.get_errors(), msg=response.get_errors())

    def test_open_goal_positions_are_kept(self):
        """Unmatched goals keep their positions on each side."""
        response = self.server.run(Command(cmd="theorem multi (h : 1 = 1) : (1 = 1) ∧ (2 = 2) := by\n  sorry"))
        self.assertFalse(response.get_errors(), msg=response.get_errors())
        step = self.server.run(ProofStep(proof_state=response.sorries[0].proof_state, tactic="refine ⟨?_, ?_⟩"))
        self.assertEqual(len(step.goals), 2)
        state_multi = step.proof_state
        state_single, _ = self.make_state("theorem single (h : 1 = 1) : 1 = 1 := by\n  sorry")

        result = self.comparator.compare(state_multi, state_single)
        self.assertEqual(result.verdict, GoalVerdict.DIFFERENT)
        self.assertEqual(result.open_goals_a, [1])
        self.assertEqual(result.open_goals_b, [])
        matched = [m for m in result.matches if m.goal_b is not None and m.goal_a is not None]
        self.assertEqual(len(matched), 1)
        self.assertEqual((matched[0].goal_a, matched[0].goal_b), (0, 0))

    def test_merge_candidates_complete_from_their_own_start_state(self):
        """Each branch of a candidate merge is genuinely completed from its own starting
        state; completing one branch never completes the other, and lemma statements
        stay as declared."""
        state_a, env = self.make_state(
            "theorem trans_a {a b c : Nat} (h1 : a ≤ b) (h2 : b ≤ c) : a ≤ c := by\n  sorry"
        )
        state_b, env = self.make_state(
            "theorem trans_b {x y z : Nat} (h1 : x ≤ y) (h2 : y ≤ z) : x ≤ z := by\n  sorry", env=env
        )
        result = self.comparator.compare(state_a, state_b)
        self.assertEqual(result.verdict, GoalVerdict.INTERCHANGEABLE)

        # complete branch A from its own start state
        done_a = self.server.run(ProofStep(proof_state=state_a, tactic="exact Nat.le_trans h1 h2"))
        self.assertEqual(done_a.proof_status, "Completed")

        # branch B is unaffected: still has its own open goal
        probe_b = self.server.run(ProofStep(proof_state=state_b, tactic="skip"))
        self.assertEqual(probe_b.goals, ["x y z : Nat\nh1 : x ≤ y\nh2 : y ≤ z\n⊢ x ≤ z"])
        self.assertEqual(probe_b.proof_status, "Incomplete: open goals remain")

        # branch B is completed from its own start state, not via branch A
        done_b = self.server.run(ProofStep(proof_state=state_b, tactic="exact Nat.le_trans h1 h2"))
        self.assertEqual(done_b.proof_status, "Completed")

        # lemma statements are unchanged
        for name in ("trans_a", "trans_b"):
            check = self.server.run(
                Command(
                    cmd=f"example : ∀ {{a b c : Nat}}, a ≤ b → b ≤ c → a ≤ c := @{name}",
                    env=env,
                )
            )
            self.assertFalse(check.get_errors(), msg=f"statement of {name} changed: {check.get_errors()}")

    def test_reused_names_do_not_transfer_proofs(self):
        """Two branches reusing the same hypothesis names but stating different things
        are different goals; a proof of one cannot complete the other."""
        state_a, _ = self.make_state("theorem reuse_a (n : Nat) (h : n = 1) : n = 1 := by\n  sorry")
        state_b, _ = self.make_state("theorem reuse_b (n : Nat) (h : n = 2) : n = 2 := by\n  sorry")

        result = self.comparator.compare(state_a, state_b)
        self.assertEqual(result.verdict, GoalVerdict.DIFFERENT)

        done_a = self.server.run(ProofStep(proof_state=state_a, tactic="exact h"))
        self.assertEqual(done_a.proof_status, "Completed")
        probe_b = self.server.run(ProofStep(proof_state=state_b, tactic="skip"))
        self.assertEqual(probe_b.proof_status, "Incomplete: open goals remain")

    def test_comparison_is_symmetric(self):
        """Swapping the two samples yields the same conclusion."""
        state_a, _ = self.make_state("theorem sym_a (a b : Nat) (h : a = b) : b = a := by\n  sorry")
        state_b, _ = self.make_state("theorem sym_b (x y : Nat) (h : x = y) : y = x := by\n  sorry")
        state_c, _ = self.make_state("theorem sym_c (x y : Nat) (h : x = y) : x = y := by\n  sorry")

        self.assertEqual(
            self.comparator.compare(state_a, state_b).verdict,
            self.comparator.compare(state_b, state_a).verdict,
        )
        self.assertEqual(
            self.comparator.compare(state_a, state_c).verdict,
            self.comparator.compare(state_c, state_a).verdict,
        )
        self.assertEqual(self.comparator.compare(state_a, state_b).verdict, GoalVerdict.INTERCHANGEABLE)
        self.assertEqual(self.comparator.compare(state_a, state_c).verdict, GoalVerdict.DIFFERENT)

    def test_repeated_comparison_does_not_replay_session(self):
        """Repeated comparisons of explicitly renamed states are served from caches
        without any further Lean server interaction."""
        state_a, _ = self.make_state("theorem cache_a (a b : Nat) (h : a = b) : b = a := by\n  sorry")
        state_b, _ = self.make_state("theorem cache_b (x y : Nat) (h : x = y) : y = x := by\n  sorry")

        comparator = GoalComparator(self.server)
        first = comparator.compare(state_a, state_b)
        self.assertEqual(first.verdict, GoalVerdict.INTERCHANGEABLE)

        with unittest.mock.patch.object(self.server, "run", wraps=self.server.run) as spy:
            second = comparator.compare(state_a, state_b)
            reverse = comparator.compare(state_b, state_a)
        self.assertEqual(spy.call_count, 0)
        self.assertEqual(second.verdict, GoalVerdict.INTERCHANGEABLE)
        self.assertEqual(reverse.verdict, GoalVerdict.INTERCHANGEABLE)

    def test_comparison_does_not_bind_metavariables(self):
        """Comparing does not turn unassigned metavariables into assigned ones and
        leaves the proof state usable."""
        response = self.server.run(Command(cmd="theorem mvar_sample : ∃ n : Nat, n = 0 := by\n  sorry"))
        self.assertFalse(response.get_errors(), msg=response.get_errors())
        step = self.server.run(ProofStep(proof_state=response.sorries[0].proof_state, tactic="refine ⟨?_, ?_⟩"))
        state = step.proof_state
        goals_before = step.goals

        other, _ = self.make_state("theorem mvar_other (a b : Nat) (h : a = b) : b = a := by\n  sorry")
        self.comparator.compare(state, other)
        self.comparator.compare(state, state)

        # goals are unchanged by the comparisons
        probe = self.server.run(ProofStep(proof_state=state, tactic="skip"))
        self.assertEqual(probe.goals, goals_before)
        self.assertTrue(any("?" in goal for goal in probe.goals))

        # the metavariable is still free to be assigned by the actual proof
        step1 = self.server.run(ProofStep(proof_state=state, tactic="exact 0"))
        self.assertEqual(step1.proof_status, "Incomplete: open goals remain")
        step2 = self.server.run(ProofStep(proof_state=step1.proof_state, tactic="rfl"))
        self.assertEqual(step2.proof_status, "Completed")


if __name__ == "__main__":
    unittest.main()
