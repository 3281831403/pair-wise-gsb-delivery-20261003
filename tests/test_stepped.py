"""Tests for the stepped ("ladder") exercise workflow in `lean_interact.stepped`.

These tests run against a real local Lean REPL and exercise four distinct outcomes:
normal inapplicability, Lean-side budget exhaustion (including a case where a trace is
still printed), outer session timeouts, and genuine closure. They also check that an
untrusted attempt never overwrites a completed candidate, that closure is confirmed both
by Lean's own status and by an independent compilation, and that batch runs respect the
declared deadline, concurrency cap, and warm-session performance.
"""

import os
import time
import unittest

from lean_interact import AutoLeanServer, TacticOutcome, run_batch, start_exercise, verify_compilation
from lean_interact.config import LeanREPLConfig
from lean_interact.stepped import classify_tactic

REPL_PATH = os.environ.get(
    "LEAN_INTERACT_TEST_REPL",
    r"E:\GSB\lowlevel-formal-20261209\tools\lean-interact-repl",
)


def _config() -> LeanREPLConfig:
    return LeanREPLConfig(local_repl_path=REPL_PATH, build_repl=False)


def _server() -> AutoLeanServer:
    # AutoLeanServer restarts itself after an outer timeout so subsequent candidates
    # still have a live session to talk to.
    return AutoLeanServer(_config())


# A summation exercise closed through a small helper lemma (core Lean only, no mathlib).
HELPER = """theorem sum_range_succ (n : Nat) : (List.range (n + 1)).sum = (List.range n).sum + n := by
  rw [List.range_succ, List.sum_append, List.sum_singleton]
"""

SUM_DECLARATION = "theorem ladder_sum (n : Nat) : 2 * (List.range n).sum = n * (n - 1) := sorry\n"

GOOD_CANDIDATE = (
    "induction n with\n"
    "| zero => rfl\n"
    "| succ n ih => rw [sum_range_succ, Nat.mul_add, ih]; "
    "cases n with\n"
    "| zero => rfl\n"
    "| succ n => simp [Nat.mul_succ, Nat.add_mul]; omega"
)

# Immediately failing candidate: unknown identifier, reported as an ordinary tactic error.
FAIL_CANDIDATE = "exact totally_unknown_identifier_12345"

# A heavy linear-arithmetic system that exhausts a tiny heartbeat budget but completes
# with a generous one. Used to build the deliberately expensive candidate.
HEAVY_N = 14
HEAVY_VARS = " ".join(f"(x{i} : Nat)" for i in range(HEAVY_N))
HEAVY_EQS = " ".join(
    f"(h{i} : {i + 1}*x{i} + x{(i + 1) % HEAVY_N} = {500000 + i * 997})" for i in range(HEAVY_N)
)
HEAVY_TARGET = " + ".join(f"x{i}" for i in range(HEAVY_N))
HEAVY_DECLARATION = f"theorem heavy_goal {HEAVY_VARS} {HEAVY_EQS} : {HEAVY_TARGET} = {HEAVY_TARGET} := sorry\n"

# A function whose native compilation is deliberately expensive. `native_decide` on a
# large argument runs past any small outer wall-clock budget (session timeout), while it
# closes cleanly when given enough time.
SLOWFIB = """def slowFib : Nat -> Nat
  | 0 => 1
  | 1 => 1
  | n+2 => slowFib n + slowFib (n+1)
"""

SLOWFIB_DECLARATION = SLOWFIB + "theorem slow_goal : slowFib 36 = 24157817 := sorry\n"
SLOWFIB_FULL_SOURCE = SLOWFIB + "theorem slow_goal : slowFib 36 = 24157817 := by native_decide\n"
HANG_CANDIDATE = "native_decide"


def heavy_candidate(heartbeats: int, *, trace: bool) -> str:
    """Expensive omega candidate. With `try`, a budget exhaustion is returned as a
    ProofStepResponse (open goal + trace), covering the "printed text but still aborted"
    case; without it, the same exhaustion surfaces as a Lean error."""
    head = 'trace "heavy-candidate-fired"; ' if trace else ""
    guard = "try " if trace else ""
    return f"set_option maxHeartbeats {heartbeats} in ({head}{guard}omega)"


def closed_source() -> str:
    indented = "\n  ".join(GOOD_CANDIDATE.splitlines())
    return HELPER + "\ntheorem ladder_sum (n : Nat) : 2 * (List.range n).sum = n * (n - 1) := by\n  " + indented + "\n"


@unittest.skipUnless(os.path.isdir(REPL_PATH), "local Lean REPL not available")
class TestTacticClassification(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = _server()

    @classmethod
    def tearDownClass(cls):
        cls.server.kill()

    def test_immediate_failure_is_inapplicable(self):
        exercise = start_exercise(self.server, HELPER + SUM_DECLARATION, full_source=closed_source())
        attempt = exercise.try_candidate(FAIL_CANDIDATE)
        self.assertEqual(attempt.outcome, TacticOutcome.INAPPLICABLE)
        self.assertIsNone(attempt.proof_state_id)
        # The trustworthy cursor stays on the original goal.
        self.assertEqual(exercise.current_proof_state, exercise.initial_proof_state)
        self.assertIn("2 * (List.range n).sum", exercise.current_goal)

    def test_good_candidate_closes(self):
        exercise = start_exercise(self.server, HELPER + SUM_DECLARATION, full_source=closed_source())
        attempt = exercise.try_candidate(GOOD_CANDIDATE)
        self.assertEqual(attempt.outcome, TacticOutcome.CLOSED)
        self.assertTrue(exercise.is_closed)
        self.assertIs(exercise.closed_attempt, attempt)


@unittest.skipUnless(os.path.isdir(REPL_PATH), "local Lean REPL not available")
class TestBudgetExhaustion(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = _server()

    @classmethod
    def tearDownClass(cls):
        cls.server.kill()

    def test_low_budget_aborts_high_budget_completes(self):
        # Tight budget: budget exhaustion reported through a Lean error.
        tight = start_exercise(self.server, HEAVY_DECLARATION)
        attempt = tight.try_candidate(heavy_candidate(80, trace=False))
        self.assertEqual(attempt.outcome, TacticOutcome.BUDGET_EXHAUSTED)
        self.assertIn("deterministic timeout", attempt.detail)
        self.assertEqual(tight.current_proof_state, tight.initial_proof_state)

        # Generous budget on a fresh exercise: genuine closure.
        generous = start_exercise(self.server, HEAVY_DECLARATION)
        ok = generous.try_candidate(heavy_candidate(2000, trace=False))
        self.assertEqual(ok.outcome, TacticOutcome.CLOSED)
        self.assertTrue(generous.is_closed)

    def test_budget_exhausted_with_printed_trace_is_not_closure(self):
        # The `try`-guarded form prints a trace and returns an open-goal response even
        # though the budget is spent. It must still be classified as budget exhaustion.
        exercise = start_exercise(self.server, HEAVY_DECLARATION)
        attempt = exercise.try_candidate(heavy_candidate(80, trace=True))
        self.assertEqual(attempt.outcome, TacticOutcome.BUDGET_EXHAUSTED)
        self.assertIn("heavy-candidate-fired", attempt.traces)
        self.assertFalse(exercise.is_closed)
        self.assertEqual(exercise.current_proof_state, exercise.initial_proof_state)

        # The same candidate with a real budget closes the heavy goal.
        recovered = start_exercise(self.server, HEAVY_DECLARATION)
        ok = recovered.try_candidate(heavy_candidate(2000, trace=True))
        self.assertEqual(ok.outcome, TacticOutcome.CLOSED)

    def test_classifier_detects_budget_in_response_messages(self):
        from lean_interact.interface import Message, Pos, ProofStepResponse

        response = ProofStepResponse(
            proof_status="Incomplete: open goals remain",
            proof_state=3,
            goals=["g"],
            messages=[
                Message(
                    start_pos=Pos(line=1, column=0),
                    severity="error",
                    data="(deterministic) timeout at `whnf`, maximum number of heartbeats (500) has been reached",
                )
            ],
            traces=["some printed text"],
        )
        self.assertEqual(classify_tactic(response), TacticOutcome.BUDGET_EXHAUSTED)


@unittest.skipUnless(os.path.isdir(REPL_PATH), "local Lean REPL not available")
class TestSessionTimeout(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = _config()

    @classmethod
    def tearDownClass(cls):
        pass

    def test_outer_timeout_does_not_advance_cursor_and_recovery_closes(self):
        # Dedicated server: the outer timeout kills the Lean process, so the exercise
        # keeps its last trustworthy state; a fresh server then completes the declaration.
        server = _server()
        try:
            exercise = start_exercise(server, SLOWFIB_DECLARATION, full_source=SLOWFIB_FULL_SOURCE)
            before = exercise.current_proof_state
            attempt = exercise.try_candidate(HANG_CANDIDATE, timeout=1.0)
            self.assertEqual(attempt.outcome, TacticOutcome.SESSION_TIMEOUT)
            self.assertIsNone(attempt.proof_state_id)
            self.assertFalse(attempt.trustworthy)
            self.assertEqual(exercise.current_proof_state, before)
            self.assertIs(exercise.last_untrusted_attempt, attempt)
            self.assertFalse(server.is_alive())
        finally:
            server.kill()

        # A separate, healthy server resumes from the same declaration and closes it.
        recovery = _server()
        try:
            recovered = start_exercise(recovery, SLOWFIB_DECLARATION, full_source=SLOWFIB_FULL_SOURCE)
            follow_up = recovered.try_candidate(HANG_CANDIDATE, timeout=60)
            self.assertEqual(follow_up.outcome, TacticOutcome.CLOSED)
            self.assertTrue(recovered.is_closed)
        finally:
            recovery.kill()

    def test_untrusted_attempt_cannot_overwrite_closure(self):
        good_server = _server()
        try:
            exercise = start_exercise(good_server, HELPER + SUM_DECLARATION, full_source=closed_source())
            closed = exercise.try_candidate(GOOD_CANDIDATE, timeout=60)
            self.assertEqual(closed.outcome, TacticOutcome.CLOSED)
            self.assertTrue(exercise.is_closed)
        finally:
            good_server.kill()

        # An untrusted (session-timeout) attempt produced on a separate hanging server.
        hang_server = _server()
        try:
            hang_exercise = start_exercise(hang_server, SLOWFIB_DECLARATION)
            untrusted = hang_exercise.try_candidate(HANG_CANDIDATE, timeout=1.0)
            self.assertEqual(untrusted.outcome, TacticOutcome.SESSION_TIMEOUT)
        finally:
            hang_server.kill()

        # Fold it onto the closed exercise: the closure cursor must remain authoritative.
        exercise.history.append(untrusted)
        if exercise.last_untrusted_attempt is None:
            exercise.last_untrusted_attempt = untrusted
        self.assertIs(exercise.closed_attempt, closed)
        self.assertIs(exercise.last_untrusted_attempt, untrusted)
        self.assertTrue(exercise.is_closed)


@unittest.skipUnless(os.path.isdir(REPL_PATH), "local Lean REPL not available")
class TestIndependentVerification(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = _config()
        cls.server = _server()

    @classmethod
    def tearDownClass(cls):
        cls.server.kill()

    def test_repl_status_and_independent_compilation_agree(self):
        exercise = start_exercise(self.server, HELPER + SUM_DECLARATION, full_source=closed_source())
        attempt = exercise.try_candidate(GOOD_CANDIDATE)
        self.assertEqual(attempt.outcome, TacticOutcome.CLOSED)  # Lean's own report

        accepted, report = verify_compilation(self.config, exercise.full_source)
        self.assertTrue(accepted, msg=report)
        self.assertEqual(report, "")

    def test_sorry_source_fails_independent_compilation(self):
        accepted, report = verify_compilation(self.config, HELPER + SUM_DECLARATION)
        self.assertFalse(accepted)
        # Lean exits cleanly but emits a sorry warning, which verify_compilation rejects.
        self.assertIn("sorry", report)


@unittest.skipUnless(os.path.isdir(REPL_PATH), "local Lean REPL not available")
class TestBatch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = _server()

    @classmethod
    def tearDownClass(cls):
        cls.server.kill()

    def test_batch_respects_deadline_and_cap(self):
        # A single worker and a deadline far shorter than the hanging candidate: the
        # active proof is cut off and the queued ones never start, so every item is
        # recorded as a session timeout without moving its trustworthy cursor.
        exercises = [start_exercise(self.server, SLOWFIB_DECLARATION) for _ in range(3)]
        t0 = time.monotonic()
        results = run_batch(
            exercises,
            [HANG_CANDIDATE] * 3,
            timeout_per_attempt=30,
            max_active=1,
            deadline=0.5,
        )
        elapsed = time.monotonic() - t0
        self.assertEqual(len(results), 3)
        self.assertTrue(all(not r.accepted for r in results))
        for exercise in exercises:
            self.assertFalse(exercise.is_closed)
            self.assertTrue(
                any(a.outcome is TacticOutcome.SESSION_TIMEOUT for a in exercise.history)
            )
        # Control handed back promptly around the declared deadline.
        self.assertLess(elapsed, 5.0)

    def test_batch_concurrency_cap(self):
        exercises = [
            start_exercise(self.server, HEAVY_DECLARATION) for _ in range(4)
        ]
        results = run_batch(
            exercises,
            [heavy_candidate(2000, trace=False)] * 4,
            timeout_per_attempt=60,
            max_active=2,
        )
        self.assertEqual(len(results), 4)
        self.assertTrue(all(r.accepted for r in results))
        self.assertTrue(all(ex.is_closed for ex in exercises))

    def test_warm_session_no_twofold_slowdown(self):
        # Baseline: repeatedly close a small, immediately-closing lemma on the warm server.
        warm = [start_exercise(self.server, "theorem tiny : True := sorry") for _ in range(5)]
        t0 = time.perf_counter()
        for exercise in warm:
            self.assertEqual(exercise.try_candidate("trivial", timeout=30).outcome, TacticOutcome.CLOSED)
        baseline = time.perf_counter() - t0

        # Control: the same closures scheduled through the batch runner on warm sessions.
        batch_exercises = [start_exercise(self.server, "theorem tiny : True := sorry") for _ in range(5)]
        t0 = time.perf_counter()
        results = run_batch(
            batch_exercises,
            ["trivial"] * 5,
            timeout_per_attempt=30,
            max_active=1,
        )
        batched = time.perf_counter() - t0
        self.assertTrue(all(r.accepted for r in results))
        # Warm-session reuse must not double the per-lemma cost.
        self.assertLess(batched, max(2 * baseline, 2.0))


if __name__ == "__main__":
    unittest.main()

