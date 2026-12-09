"""End-to-end checks for the midpoint bounded-rationals exercise.

These drive the *real* SerAPI driver and cross-check with the standalone
``coqc`` binary, so they are skipped when no Rocq toolchain is on disk.

To run::

    python -m candidates.tests.test_midpoint
"""

from __future__ import annotations

import unittest
from pathlib import Path

from candidates._test_support import COQC, COQLIB, HAVE_ROCQ
from candidates.checker import Candidate, MessageTable, Verdict, \
    check_candidates, run_compiler, run_driver
from candidates.cli import declaration_name, load_candidates


EXERCISE_DIR = Path(__file__).resolve().parents[1] / "exercises" / "midpoint"


def driver_factory():
    from alectryon.serapi import SerAPI
    return SerAPI(args=(f"--coqlib={COQLIB}",), fpath="candidate.v")


@unittest.skipUnless(HAVE_ROCQ, "Rocq toolchain not available")
class MidpointExerciseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.candidates = load_candidates(sorted(EXERCISE_DIR.glob("*.v")))
        cls.by_name = {c.name: c for c in cls.candidates}

    def test_all_three_required_verdicts_present(self):
        report = check_candidates(self.candidates, driver_factory,
                                  coqc=str(COQC), quiet=True)
        verdicts = {c["name"]: c["verdict"] for c in report["candidates"]}
        self.assertEqual(verdicts["a_plain_pass"], Verdict.PASS.value)
        self.assertEqual(verdicts["b_warning_pass"],
                         Verdict.PASS_WITH_WARNINGS.value)
        self.assertEqual(verdicts["c_missing_helper_fail"], Verdict.FAIL.value)

    def test_warning_candidate_still_compiles(self):
        table = MessageTable()
        result = run_driver(driver_factory, self.by_name["b_warning_pass"],
                            table)
        self.assertEqual(result.verdict, Verdict.PASS_WITH_WARNINGS)
        # The deprecation text is what makes it a warning rather than a pass.
        self.assertTrue(any("deprecated" in table.messages[i]
                            for i in result.messages))

    def test_failure_points_at_middle_goal_not_qed(self):
        result = run_driver(driver_factory,
                            self.by_name["c_missing_helper_fail"],
                            MessageTable())
        self.assertEqual(result.verdict, Verdict.FAIL)
        self.assertIsNotNone(result.failure)
        # The failure is on the tactic invoking the missing helper, which sits
        # in the middle of the proof rather than on the closing ``Qed.``.
        self.assertNotIn("Qed", result.failure["sentence"])
        self.assertIn("half_nonneg", result.failure["sentence"])

    def test_equal_and_swapped_endpoint_cases_pass(self):
        for name in ("d_equal_endpoints", "e_swapped_endpoints"):
            result = run_driver(driver_factory, self.by_name[name],
                                MessageTable())
            self.assertEqual(result.verdict, Verdict.PASS, name)

    def test_identical_errors_keep_distinct_declarations(self):
        report = check_candidates(
            [self.by_name["f_duplicate_error_alpha"],
             self.by_name["g_duplicate_error_beta"]],
            driver_factory, quiet=True)
        decls = [c["declaration"] for c in report["candidates"]]
        self.assertEqual(decls, ["midpoint_duplicate_error_alpha",
                                 "midpoint_duplicate_error_beta"])
        # Both fail, and both point at the single shared error message.
        error_refs = [tuple(c["failure"]["message_refs"])
                      for c in report["candidates"]]
        self.assertEqual(len(set(error_refs)), 1)
        shared = report["messages"][error_refs[0][0]]
        self.assertIn("The variable half_nonneg was not found", shared)

    def test_driver_and_compiler_agree(self):
        report = check_candidates(self.candidates, driver_factory,
                                  coqc=str(COQC), quiet=True)
        for cand in report["candidates"]:
            driver_failed = cand["verdict"] == Verdict.FAIL.value
            compiler_failed = cand["compiler"]["returncode"] != 0
            self.assertEqual(driver_failed, compiler_failed, cand["name"])

    def test_declaration_name_extraction(self):
        self.assertEqual(
            declaration_name("Lemma my_lemma (x : nat) : True."),
            "my_lemma")
        self.assertEqual(
            declaration_name("Theorem T : False.\nProof. Qed."), "T")


if __name__ == "__main__":
    unittest.main(verbosity=2)
