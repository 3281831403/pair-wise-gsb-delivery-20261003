"""Unit tests for the batch candidate checker.

These tests use in-memory fake drivers and compilers so they run without a
real Coq install; the end-to-end tests in ``test_midpoint.py`` exercise the
actual SerAPI driver and ``coqc`` binary when available.

To run::

    python -m candidates.tests.test_checker
"""

from __future__ import annotations

import unittest
import uuid
from pathlib import Path

from candidates._test_support import WORKSPACE_TMP

from alectryon.core import Message, Sentence, Text

from candidates.checker import Candidate, DriverInterrupted, \
    MessageTable, Verdict, check_candidates, evaluate_fragments, \
    read_report, run_compiler, run_driver, write_report


def sentence(contents: str, *messages: str, error: bool = False) -> Sentence:
    prefix = "Error: " if error else ""
    return Sentence(contents=contents,
                    messages=[Message(prefix + m) for m in messages],
                    goals=[])


class FakeDriver:
    """A driver double replaying precomputed fragments, optionally crashing."""

    def __init__(self, fragment_sets, interrupt_after=None):
        self.fragment_sets = fragment_sets
        self.interrupt_after = interrupt_after
        self.observer = None

    def annotate(self, chunks):
        fragments = self.fragment_sets[chunks[0]]
        if self.interrupt_after is not None:
            partial = fragments[:self.interrupt_after]
            raise DriverInterrupted(partial)
        return [fragments]


class MessageTableTests(unittest.TestCase):
    def test_intern_deduplicates(self):
        table = MessageTable()
        self.assertEqual(table.intern("boom"), 0)
        self.assertEqual(table.intern("boom"), 0)
        self.assertEqual(table.intern("warn"), 1)
        self.assertEqual(table.messages, ["boom", "warn"])

    def test_trailing_whitespace_normalized(self):
        table = MessageTable()
        self.assertEqual(table.intern("x\n"), table.intern("x"))
        self.assertEqual(len(table.messages), 1)


class EvaluateFragmentsTests(unittest.TestCase):
    def test_plain_pass(self):
        fragments = [Text("\n"), sentence("Check nat."), sentence("Qed.")]
        verdict, records, refs, failure = evaluate_fragments(
            fragments, MessageTable())
        self.assertEqual(verdict, Verdict.PASS)
        self.assertIsNone(failure)
        self.assertEqual(len(records), 2)
        self.assertEqual(refs, [])

    def test_warning_pass(self):
        fragments = [sentence("exact (half_nonneg q H).",
                              "Warning: Notation half_nonneg is deprecated.")]
        verdict, _records, _refs, failure = evaluate_fragments(
            fragments, MessageTable())
        self.assertEqual(verdict, Verdict.PASS_WITH_WARNINGS)
        self.assertIsNone(failure)

    def test_failure_truncates_checked_region(self):
        fragments = [
            sentence("Proof."),
            sentence("apply half_nonneg.", "not found", error=True),
            sentence("Qed."),  # past the error: must be dropped
        ]
        verdict, records, _refs, failure = evaluate_fragments(
            fragments, MessageTable())
        self.assertEqual(verdict, Verdict.FAIL)
        self.assertIsNotNone(failure)
        self.assertEqual([s.contents for s in records],
                         ["Proof.", "apply half_nonneg."])
        self.assertTrue(records[-1].has_error)

    def test_ml_loading_chatter_is_informational(self):
        fragments = [sentence(
            "From Coq Require Import QArith.",
            "[Loading ML file ring_plugin.cmxs ... done]")]
        verdict, _records, refs, _failure = evaluate_fragments(
            fragments, MessageTable())
        self.assertEqual(verdict, Verdict.PASS)
        self.assertEqual(refs, [])


class RunDriverTests(unittest.TestCase):
    def _candidate(self, source="Lemma x : True."):
        return Candidate(name="cand", declaration="x", source=source)

    def test_interruption_after_partial_output_is_partial(self):
        fragments = [sentence("Lemma x : True."),
                     sentence("Proof."),
                     sentence("exact I.")]
        factory = lambda: FakeDriver(
            {"Lemma x : True.": fragments}, interrupt_after=2)
        result = run_driver(factory, self._candidate(), MessageTable())
        self.assertEqual(result.verdict, Verdict.PARTIAL)
        self.assertEqual([s.contents for s in result.sentences],
                         ["Lemma x : True.", "Proof."])
        self.assertIn("interrupted", result.detail)

    def test_interruption_before_any_output_is_unchecked(self):
        factory = lambda: FakeDriver(
            {"Lemma x : True.": [sentence("Lemma x : True.")]},
            interrupt_after=0)
        result = run_driver(factory, self._candidate(), MessageTable())
        self.assertEqual(result.verdict, Verdict.UNCHECKED)

    def test_interruption_isolated_per_candidate(self):
        # A dying driver for one candidate must not poison the verdict of the
        # next one, which uses a fresh driver instance.
        good = [sentence("Lemma y : True."), sentence("exact I.")]
        bad_source = "Lemma x : True."

        def factory():
            raise AssertionError("factory should not be called directly")

        sources = {
            "bad": (FakeDriver({bad_source: [sentence(bad_source)]},
                                interrupt_after=1), bad_source),
            "good": (FakeDriver({"good": good}), "good"),
        }

        def make_driver():
            driver, _ = sources[make_driver.current]
            return driver

        results = []
        for current in ("bad", "good"):
            make_driver.current = current
            _, source = sources[current]
            results.append(run_driver(
                make_driver, Candidate(current, current, source),
                MessageTable()))
        self.assertEqual(results[0].verdict, Verdict.PARTIAL)
        self.assertEqual(results[1].verdict, Verdict.PASS)


class FakeCompiler:
    def __init__(self, outcomes):
        self.outcomes = outcomes
        self.calls = []

    def __call__(self, coqc, source, workdir, timeout, table, extra_args=()):
        self.calls.append(source)
        code, lines = self.outcomes[source]
        from candidates.checker import CompilerResult
        return CompilerResult(code, table.intern_all(lines))


class CheckCandidatesTests(unittest.TestCase):
    def _candidates(self):
        return [
            Candidate("ok", "ok_lemma", "OK"),
            Candidate("warn", "warn_lemma", "WARN"),
            Candidate("broken", "broken_lemma", "FAIL"),
        ]

    def _driver_factory(self):
        return lambda: FakeDriver({
            "OK": [sentence("Lemma ok_lemma : True.")],
            "WARN": [sentence("Lemma warn_lemma : True.",
                              "Warning: deprecated.")],
            "FAIL": [sentence("Lemma broken_lemma : False.",
                              "missing", error=True)],
        })

    def test_summary_and_usability(self):
        report = check_candidates(
            self._candidates(), self._driver_factory(), quiet=True)
        self.assertEqual(report["summary"],
                         {"pass": 1, "pass_with_warnings": 1,
                          "fail": 1, "partial": 0, "unchecked": 0})
        by_name = {c["name"]: c for c in report["candidates"]}
        self.assertTrue(by_name["ok"]["usable_as_sample"])
        self.assertTrue(by_name["warn"]["usable_as_sample"])
        self.assertFalse(by_name["broken"]["usable_as_sample"])

    def test_shared_message_stored_once(self):
        # Two failing candidates with the same error text share one table entry.
        candidates = [
            Candidate("f1", "decl_one", "A"),
            Candidate("f2", "decl_two", "B"),
        ]
        shared = [sentence("apply missing.", "no such helper", error=True)]
        factory = lambda: FakeDriver({"A": shared, "B": shared})
        report = check_candidates(candidates, factory, quiet=True)
        error_texts = [m for m in report["messages"] if "no such helper" in m]
        self.assertEqual(len(error_texts), 1)
        decls = {c["name"]: c["declaration"] for c in report["candidates"]}
        self.assertEqual(decls, {"f1": "decl_one", "f2": "decl_two"})

    def test_deadline_marks_remaining_unchecked(self):
        candidates = [Candidate(f"c{i}", f"d{i}", f"S{i}") for i in range(3)]
        factory = lambda: FakeDriver(
            {f"S{i}": [sentence(f"Lemma d{i} : True.")] for i in range(3)})
        # A zero deadline means no candidate can be started.
        report = check_candidates(candidates, factory, deadline=0.0,
                                  quiet=True)
        self.assertEqual(report["summary"][Verdict.UNCHECKED.value], 3)
        self.assertTrue(all(
            c["verdict"] == Verdict.UNCHECKED.value
            for c in report["candidates"]))

    def test_concurrent_run_preserves_input_order_and_verdicts(self):
        candidates = self._candidates()
        report = check_candidates(candidates, self._driver_factory(),
                                  jobs=3, quiet=True)
        self.assertEqual([c["name"] for c in report["candidates"]],
                         [c.name for c in candidates])
        self.assertEqual(report["summary"],
                         {"pass": 1, "pass_with_warnings": 1,
                          "fail": 1, "partial": 0, "unchecked": 0})

    def test_concurrent_deadline_marks_excess_unchecked(self):
        import time as time_module

        class SlowDriver(FakeDriver):
            def annotate(self, chunks):
                time_module.sleep(0.2)
                return super().annotate(chunks)

        candidates = [Candidate(f"c{i}", f"d{i}", f"S{i}") for i in range(6)]
        factory = lambda: SlowDriver(
            {f"S{i}": [sentence(f"Lemma d{i} : True.")] for i in range(6)})
        report = check_candidates(candidates, factory, jobs=2,
                                  deadline=0.1, quiet=True)
        self.assertGreater(report["summary"][Verdict.UNCHECKED.value], 0)
        # Whatever was checked still carries a concrete verdict, never None.
        for cand in report["candidates"]:
            self.assertIn(cand["verdict"], {v.value for v in Verdict})

    def test_report_roundtrip_resolves_message_refs(self):
        report = check_candidates(
            self._candidates(), self._driver_factory(), quiet=True)
        d = WORKSPACE_TMP / f"report-{uuid.uuid4().hex}"
        d.mkdir(parents=True, exist_ok=True)
        path = d / "report.json"
        write_report(report, path)
        loaded = read_report(path)
        self.assertIn("message_texts", loaded["candidates"][0])
        broken = next(c for c in loaded["candidates"]
                      if c["name"] == "broken")
        self.assertTrue(any("missing" in t for t in broken["message_texts"]))

    def test_independent_compiler_cross_check(self):
        compiler = FakeCompiler({
            "OK": (0, []),
            "WARN": (0, ["Warning: deprecated."]),
            "FAIL": (1, ["Error: no such helper."]),
        })
        import candidates.checker as checker
        original = checker.run_compiler
        checker.run_compiler = compiler
        try:
            report = check_candidates(
                self._candidates(), self._driver_factory(),
                coqc="coqc", quiet=True)
        finally:
            checker.run_compiler = original
        by_name = {c["name"]: c for c in report["candidates"]}
        self.assertEqual(by_name["ok"]["compiler"]["returncode"], 0)
        self.assertEqual(by_name["broken"]["compiler"]["returncode"], 1)
        # Driver and standalone compiler agree on pass/fail direction.
        for cand in report["candidates"]:
            driver_failed = cand["verdict"] == Verdict.FAIL.value
            compiler_failed = cand["compiler"]["returncode"] != 0
            self.assertEqual(driver_failed, compiler_failed)

    def test_compiler_timeout_reported_not_raised(self):
        # A non-existent binary path with a tiny timeout still yields a
        # structured result instead of crashing the batch.
        table = MessageTable()
        import candidates.checker as checker
        original_popen = checker.subprocess.run

        def fake_run(*_args, **_kwargs):
            raise checker.subprocess.TimeoutExpired(cmd="coqc", timeout=0.01)

        checker.subprocess.run = fake_run
        try:
            result = run_compiler("coqc", "Lemma x : True.",
                                  WORKSPACE_TMP, 0.01, table)
        finally:
            checker.subprocess.run = original_popen
        self.assertEqual(result.returncode, -1)
        self.assertIn("timed out", table.messages[result.message_refs[0]])


if __name__ == "__main__":
    unittest.main(verbosity=2)
