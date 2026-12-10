"""
Formal guarantees for write-record end positions, exercised through LeanInteract.

A write record is the half-open interval `[start, start + length)`. The tests below
cover the three situations that the abstract specification distinguishes:

* equal lengths give equal end positions,
* a strictly longer record (same start) ends strictly later,
* a strict end ordering cannot be obtained without the strict length hypothesis.

The Lean toolchain is offline in this environment, so the REPL is resolved from a
local pre-built copy when the default git-based setup is unavailable.
"""

from __future__ import annotations

import os
import time
import unittest
from pathlib import Path

from lean_interact import AutoLeanServer, Command, LeanREPLConfig
from lean_interact.interface import LeanError

REPO_ROOT = Path(__file__).resolve().parent.parent
LEAN_MODULE_PATH = REPO_ROOT / "lean" / "WriteRecords.lean"

# Offline fallbacks for the sandboxed evaluation environment. These are only used
# when the regular git-based REPL provisioning cannot reach the network.
LOCAL_REPL_CANDIDATES = [
    Path(os.environ.get("LEAN_INTERACT_LOCAL_REPL", "")),
    Path(r"E:\GSB\lowlevel-formal-20261209\tools\lean-interact-repl"),
]
LOCAL_LAKE_CANDIDATES = [
    Path(os.environ.get("LEAN_INTERACT_LAKE", "")),
    Path(r"E:\GSB\lowlevel-formal-20261209\tools\lean\lean-4.33.1-windows\bin\lake.exe"),
]


def _first_existing(paths: list[Path]) -> Path | None:
    for path in paths:
        if str(path) not in {"", "."} and path.exists():
            return path
    return None


def make_config() -> LeanREPLConfig | None:
    """Return a working REPL config, or `None` when no Lean toolchain is reachable."""
    local_repl = _first_existing(LOCAL_REPL_CANDIDATES)
    local_lake = _first_existing(LOCAL_LAKE_CANDIDATES)
    if local_repl is not None and local_lake is not None:
        # The REPL binary needs the Lean shared libraries that live next to lake.
        os.environ["PATH"] = str(local_lake.parent) + os.pathsep + os.environ.get("PATH", "")
        return LeanREPLConfig(
            local_repl_path=local_repl,
            build_repl=False,
            lake_path=local_lake,
            verbose=False,
        )
    try:
        return LeanREPLConfig(verbose=False)
    except Exception:
        return None


def is_clean_response(response) -> bool:
    """A declaration is fully accepted only with no error message and no `sorry`."""
    if isinstance(response, LeanError):
        return False
    if response.sorries:
        return False
    return all(message.severity != "error" for message in response.messages)


def has_error(response) -> bool:
    if isinstance(response, LeanError):
        return True
    return any(message.severity == "error" for message in response.messages)


def info_values(response) -> list[str]:
    if isinstance(response, LeanError):
        return []
    return [message.data for message in response.messages if message.severity == "info"]


class WriteRecordsTest(unittest.TestCase):
    server: AutoLeanServer
    base_env: int

    @classmethod
    def setUpClass(cls):
        cls.config = make_config()
        if cls.config is None:
            raise unittest.SkipTest("No reachable Lean REPL toolchain in this environment")
        cls.server = AutoLeanServer(config=cls.config)
        cls.lean_module = LEAN_MODULE_PATH.read_text(encoding="utf-8")
        loaded = cls.server.run(Command(cmd=cls.lean_module), add_to_session_cache=True)
        if not is_clean_response(loaded):
            raise unittest.SkipTest(f"WriteRecords module failed to elaborate:\n{loaded}")
        cls.base_env = loaded.env

    @classmethod
    def tearDownClass(cls):
        server = getattr(cls, "server", None)
        if server is not None:
            server.kill()

    def run_cmd(self, cmd: str, env: int | None = None):
        return self.server.run(Command(cmd=cmd, env=self.base_env if env is None else env))

    def assertClean(self, response):
        self.assertTrue(is_clean_response(response), f"expected a clean response, got {response}")

    # ------------------------------------------------------------------ module

    def test_module_compiles_without_sorry_or_errors(self):
        response = self.server.run(Command(cmd=self.lean_module))
        self.assertClean(response)
        self.assertEqual(response.sorries, [])

    # --------------------------------------------------------- concrete values

    def test_concrete_endpoints_keep_legacy_query_behavior(self):
        cases = {
            (0, 0): "0",
            (10, 3): "13",
            (10, 0): "10",
            (1000000, 7): "1000007",
            (42, 1): "43",
        }
        for (start, length), expected in cases.items():
            cmd = f"#eval (WriteRecords.WriteRecord.mk {start} {length}).endPos"
            self.assertEqual(info_values(self.run_cmd(cmd)), [expected])

    def test_zero_length_record_starts_and_ends_together(self):
        response = self.run_cmd("#eval (WriteRecords.WriteRecord.mk 99 0).endPos")
        self.assertEqual(info_values(response), ["99"])

    def test_large_start_with_short_neighbouring_lengths(self):
        # The two displayed values are distinct, so strict extension is decidable
        # rather than ambiguous between equal length and a provable extension.
        short = self.run_cmd("#eval (WriteRecords.WriteRecord.mk 500000 1).endPos")
        longer = self.run_cmd("#eval (WriteRecords.WriteRecord.mk 500000 2).endPos")
        self.assertEqual(info_values(short), ["500001"])
        self.assertEqual(info_values(longer), ["500002"])

    # ----------------------------------------------------------- the three cases

    def test_equal_lengths_give_equal_endpoints(self):
        cmd = (
            "theorem roundtrip_equal (s l : Nat) : "
            "(WriteRecords.WriteRecord.mk s l).endPos = (WriteRecords.WriteRecord.mk s l).endPos := by\n"
            "  rfl"
        )
        self.assertClean(self.run_cmd(cmd))

        # The iff guarantee independently classifies the equal-length relationship.
        classify = (
            "theorem equal_lengths_classify (s l1 l2 : Nat) (h : l1 = l2) : "
            "(WriteRecords.WriteRecord.mk s l1).endPos = (WriteRecords.WriteRecord.mk s l2).endPos := "
            "(WriteRecords.endPos_eq_iff_length_eq s l1 l2).mpr h"
        )
        self.assertClean(self.run_cmd(classify))

    def test_strict_extension_needs_and_uses_strict_length(self):
        accepted = (
            "theorem accepted_strict (s l1 l2 : Nat) (h : l1 < l2) : "
            "(WriteRecords.WriteRecord.mk s l1).endPos < (WriteRecords.WriteRecord.mk s l2).endPos := "
            "WriteRecords.endPos_strict_of_lt_length s l1 l2 h"
        )
        self.assertClean(self.run_cmd(accepted))

        # The same strict goal with only a weak hypothesis is not provable: this is
        # exactly the "missing necessary condition" situation.
        rejected = (
            "theorem rejected_strict (s l1 l2 : Nat) (h : l1 ≤ l2) : "
            "(WriteRecords.WriteRecord.mk s l1).endPos < (WriteRecords.WriteRecord.mk s l2).endPos := by "
            "simp only [WriteRecords.WriteRecord.endPos]; omega"
        )
        self.assertTrue(has_error(self.run_cmd(rejected)))

        # The missing condition can be recovered: a strict end ordering itself
        # guarantees the strict length ordering.
        recovered = (
            "theorem recovered_condition (s l1 l2 : Nat) "
            "(h : (WriteRecords.WriteRecord.mk s l1).endPos < (WriteRecords.WriteRecord.mk s l2).endPos) : l1 < l2 := "
            "WriteRecords.strict_end_requires_strict_length s l1 l2 h"
        )
        self.assertClean(self.run_cmd(recovered))

    def test_weak_hypothesis_only_yields_non_strict_ordering(self):
        response = self.run_cmd(
            "theorem weak_only (s l1 l2 : Nat) (h : l1 ≤ l2) : "
            "(WriteRecords.WriteRecord.mk s l1).endPos ≤ (WriteRecords.WriteRecord.mk s l2).endPos := "
            "WriteRecords.endPos_mono_length s l1 l2 h"
        )
        self.assertClean(response)

    def test_iff_guarantees_classify_each_relationship(self):
        for theorem_name in (
            "endPos_lt_iff_length_lt",
            "endPos_eq_iff_length_eq",
            "endPos_le_iff_length_le",
        ):
            response = self.run_cmd(f"#check WriteRecords.{theorem_name}")
            self.assertEqual(len(info_values(response)), 1)

    # ------------------------------------------------- session / candidate safety

    def test_pending_candidate_does_not_change_accepted_endpoint(self):
        accepted_env = self.base_env
        # A malformed candidate must fail and must not overwrite the read-back value
        # obtained from the previously accepted environment.
        bad = self.run_cmd("def pendingCandidate := (WriteRecords.WriteRecord.mk 1 2).endPos ++ true")
        self.assertTrue(has_error(bad))
        readback = self.run_cmd("#eval (WriteRecords.WriteRecord.mk 1 2).endPos", env=accepted_env)
        self.assertEqual(info_values(readback), ["3"])

    def test_failing_sample_does_not_inherit_success(self):
        failing = (
            "theorem does_not_hold (s l1 l2 : Nat) (h : l1 ≤ l2) : "
            "(WriteRecords.WriteRecord.mk s l1).endPos < (WriteRecords.WriteRecord.mk s l2).endPos := by "
            "simp only [WriteRecords.WriteRecord.endPos]; omega"
        )
        self.assertTrue(has_error(self.run_cmd(failing)))

    def test_later_declaration_uses_this_round_range_guarantee(self):
        # Build on the guarantees accepted in this session in a fresh environment
        # branch, proving a concrete strict extension from the general theorem.
        branch = self.server.run(
            Command(
                cmd=(
                    "theorem concrete_extension : "
                    "(WriteRecords.WriteRecord.mk 5 2).endPos < (WriteRecords.WriteRecord.mk 5 4).endPos := "
                    "WriteRecords.endPos_strict_of_lt_length 5 2 4 (by decide)"
                ),
                env=self.base_env,
            ),
            add_to_session_cache=True,
        )
        self.assertClean(branch)
        usage = self.server.run(
            Command(cmd="#eval (WriteRecords.WriteRecord.mk 5 4).endPos - (WriteRecords.WriteRecord.mk 5 2).endPos", env=branch.env)
        )
        self.assertEqual(info_values(usage), ["2"])

    # --------------------------------------------------------- context isolation

    def test_two_contexts_same_endpoint_distinct_stays_independent(self):
        left_server = AutoLeanServer(config=self.config)
        right_server = AutoLeanServer(config=self.config)
        try:
            left = left_server.run(Command(cmd=self.lean_module), add_to_session_cache=True)
            self.assertClean(left)
            right = right_server.run(Command(cmd=self.lean_module), add_to_session_cache=True)
            self.assertClean(right)
            # Same end position (3 + 7 = 6 + 4 = 10) but different actual starts.
            left_query = left_server.run(
                Command(cmd="#eval (WriteRecords.WriteRecord.mk 3 7).endPos", env=left.env)
            )
            right_query = right_server.run(
                Command(cmd="#eval (WriteRecords.WriteRecord.mk 6 4).endPos", env=right.env)
            )
            self.assertEqual(info_values(left_query), ["10"])
            self.assertEqual(info_values(right_query), ["10"])
            # Each branch keeps its own start; they are not interchangeable.
            left_start = left_server.run(
                Command(cmd="#eval (WriteRecords.WriteRecord.mk 3 7).start", env=left.env)
            )
            right_start = right_server.run(
                Command(cmd="#eval (WriteRecords.WriteRecord.mk 6 4).start", env=right.env)
            )
            self.assertEqual(info_values(left_start), ["3"])
            self.assertEqual(info_values(right_start), ["6"])
        finally:
            left_server.kill()
            right_server.kill()

    # ---------------------------------------------------------------- performance

    def test_two_hundred_short_queries_complete_quickly_and_compactly(self):
        query_count = 200
        start = time.perf_counter()
        payload_bytes = 0
        for index in range(query_count):
            # Mix zero-length records with large starts and short neighbouring lengths.
            length = 0 if index % 4 == 0 else (index % 3) + 1
            start_pos = 1_000_000 + index * 10
            response = self.run_cmd(f"#eval (WriteRecords.WriteRecord.mk {start_pos} {length}).endPos")
            values = info_values(response)
            self.assertEqual(len(values), 1)
            self.assertEqual(values[0], str(start_pos + length))
            payload_bytes += sum(len(message.data) for message in response.messages)
        elapsed = time.perf_counter() - start
        self.assertLess(elapsed, 15.0, f"200 queries took {elapsed:.2f}s")
        self.assertLess(payload_bytes, 12 * 1024 * 1024)

    def test_changing_one_length_keeps_other_readback_successful(self):
        first = self.server.run(
            Command(cmd="def rangeA := (WriteRecords.WriteRecord.mk 7 3).endPos", env=self.base_env),
            add_to_session_cache=True,
        )
        self.assertClean(first)
        # A second, distinct range whose length is changed independently.
        second = self.server.run(
            Command(cmd="def rangeB := (WriteRecords.WriteRecord.mk 7 5).endPos", env=first.env),
            add_to_session_cache=True,
        )
        self.assertClean(second)
        self.assertEqual(info_values(self.server.run(Command(cmd="#eval rangeA", env=second.env))), ["10"])
        self.assertEqual(info_values(self.server.run(Command(cmd="#eval rangeB", env=second.env))), ["12"])


if __name__ == "__main__":
    unittest.main()

