import json
import tempfile
import time
import unittest
from pathlib import Path

from lean_interact import (
    DualChannelSession,
    LeanProofVerifier,
    PartitionCondition,
    PredicateSpec,
    RecordingProofVerifier,
    context_panel,
    load_evidence,
    render_panel,
    save_evidence,
    verify_evidence,
)
from lean_interact.config import LeanREPLConfig


ROOT = Path(__file__).resolve().parents[1]


def lean_environment() -> tuple[Path, Path] | None:
    environment_file = ROOT / ".gsb-environment.json"
    candidates: list[tuple[Path, Path]] = []
    if environment_file.is_file():
        data = json.loads(environment_file.read_text(encoding="utf-8"))
        candidates.append(
            (
                Path(data["compiled_lean_interact_repl"]),
                Path(data["lake_executable"]),
            )
        )
    candidates.extend(
        [
            (
                Path(r"E:\GSB\lowlevel-formal-20261209\tools\lean-interact-repl"),
                Path(r"E:\GSB\lowlevel-formal-20261209\tools\lean\lean-4.33.1-windows\bin\lake.exe"),
            ),
            (
                Path(r"F:\GSB\batches\lowlevel-formal-20261209\tools\lean-interact-repl"),
                Path(r"F:\GSB\batches\lowlevel-formal-20261209\tools\lean\lean-4.33.1-windows\bin\lake.exe"),
            ),
        ]
    )
    for repl, lake in candidates:
        if (repl / "lean-toolchain").is_file() and (repl / ".lake" / "build" / "bin").is_dir() and lake.is_file():
            return repl, lake
    return None


class DualChannelLogicTests(unittest.TestCase):
    def setUp(self) -> None:
        self.verifier = RecordingProofVerifier()
        self.session = DualChannelSession(name="unit-session")

    def test_duplicate_positions_keep_order_and_total(self) -> None:
        inputs = [7, 7, 2, 7, 3, 2]
        context = self.session.evaluate(
            inputs,
            PredicateSpec(name="even", kind="eq", value=2),
            verifier=self.verifier,
        )

        self.assertEqual(context.left.values, [2, 2])
        self.assertEqual(context.left.positions, [2, 5])
        self.assertEqual(context.left.samples[0].occurrence, 0)
        self.assertEqual(context.left.samples[1].occurrence, 1)
        self.assertEqual(context.right.values, [7, 7, 7, 3])
        self.assertEqual(context.right.positions, [0, 1, 3, 4])
        self.assertEqual(context.left.count + context.right.count, len(inputs))
        self.assertTrue(context.invariant_complete)

    def test_constant_conditions_empty_opposite_channels_without_stale_view(self) -> None:
        inputs = [1, 2, 3, 4]
        always_true = self.session.evaluate(
            inputs,
            PredicateSpec(name="switch", kind="always_true"),
            verifier=self.verifier,
        )
        always_false = self.session.evaluate(
            inputs,
            PredicateSpec(name="switch", kind="always_false"),
            verifier=self.verifier,
        )

        self.assertEqual((always_true.left.count, always_true.right.count), (4, 0))
        self.assertTrue(always_true.right.is_empty)
        self.assertEqual((always_false.left.count, always_false.right.count), (0, 4))
        self.assertTrue(always_false.left.is_empty)

        self.session.switch_context(always_true.context_id)
        panel = context_panel(self.session.current)
        self.assertEqual(panel.context_id, always_true.context_id)
        self.assertEqual(panel.right_count, 0)
        self.assertIn(always_true.predicate_id, panel.render())
        self.assertNotIn(always_false.namespace, panel.render())

        self.session.switch_context(always_false.context_id)
        panel = context_panel(self.session.current)
        self.assertEqual(panel.left_count, 0)
        self.assertIn(always_false.predicate_id, panel.render())

    def test_same_name_equal_sizes_have_distinct_predicate_identity(self) -> None:
        inputs = [position % 20 for position in range(200)]
        first = self.session.evaluate(
            inputs,
            PredicateSpec(name="matched_size", kind="lt", value=5),
            verifier=self.verifier,
        )
        second = self.session.evaluate(
            inputs,
            PredicateSpec(name="matched_size", kind="ge", value=15),
            verifier=self.verifier,
        )

        self.assertEqual(first.condition.name, second.condition.name)
        self.assertEqual(first.left.count, second.left.count)
        self.assertEqual(first.left.count, 50)
        self.assertNotEqual(first.condition.predicate_id, second.condition.predicate_id)
        self.assertNotEqual(first.namespace, second.namespace)
        panel = render_panel(self.session, second.context_id)
        self.assertIn(second.condition.predicate_id, panel)
        self.assertIn(("x >= 15"), panel)
        self.assertIn("All contexts in this session", panel)

    def test_undecidable_condition_is_distinct_from_empty_channel(self) -> None:
        condition = PartitionCondition(
            name="no_lean_premise",
            predicate=lambda value: value > 0,
        )
        context = self.session.evaluate([0, 1, 2], condition, verifier=self.verifier)
        panel = context_panel(context).render()

        self.assertFalse(condition.decidable)
        self.assertEqual(context.claim_status, "not_formable")
        self.assertEqual(context.status, "undecidable")
        self.assertEqual(context.left.count, 2)
        self.assertEqual(context.right.count, 1)
        self.assertIsNone(context.proof)
        self.assertIn("无法形成通用声明", panel)
        self.assertNotIn("Left channel is empty", panel)

    def test_followup_declaration_references_only_own_context(self) -> None:
        inputs = [0, 1, 2, 3]
        first = self.session.evaluate(
            inputs,
            PredicateSpec(name="same_named_condition", kind="eq", value=0),
            verifier=self.verifier,
        )
        second = self.session.evaluate(
            inputs,
            PredicateSpec(name="same_named_condition", kind="eq", value=1),
            verifier=self.verifier,
        )
        first_followup = self.session.add_accepted_reference(
            first.context_id,
            declaration_name="shared_claim",
            verifier=self.verifier,
        )
        second_followup = self.session.add_accepted_reference(
            second.context_id,
            declaration_name="shared_claim",
            verifier=self.verifier,
        )

        self.assertEqual(first_followup.references, [f"{first.namespace}.total_length"])
        self.assertEqual(second_followup.references, [f"{second.namespace}.total_length"])
        self.assertIn(first.namespace, first_followup.code)
        self.assertNotIn(second.namespace, first_followup.code)
        self.assertIn(second.namespace, second_followup.code)
        self.assertNotIn(first.namespace, second_followup.code)
        self.assertEqual(self.verifier.calls, 4)

    def test_evidence_roundtrip_and_independent_stub_verification(self) -> None:
        self.session.evaluate(
            [1, 2, 3],
            PredicateSpec(name="even", kind="eq", value=2),
            verifier=self.verifier,
        )
        with tempfile.TemporaryDirectory() as temporary:
            evidence = Path(temporary) / "evidence"
            bundle = save_evidence(self.session, evidence)
            loaded = load_evidence(bundle.path)
            report = verify_evidence(bundle.path, verifier=RecordingProofVerifier())

            self.assertEqual(loaded.session_id, self.session.session_id)
            self.assertEqual(len(loaded.contexts), 1)
            self.assertEqual(loaded.contexts[0].condition.name, "even")
            self.assertTrue(report.passed)
            self.assertEqual(report.verified_count, 1)
            self.assertLess(bundle.total_bytes, 12 * 1024 * 1024)
            self.assertTrue((evidence / "session.json").is_file())

    def test_failed_verification_keeps_partition_and_later_context(self) -> None:
        failed_verifier = RecordingProofVerifier(clean=False)
        failed_context = self.session.evaluate(
            [1, 2, 3],
            PredicateSpec(name="unproved", kind="always_true"),
            verifier=failed_verifier,
        )
        good_context = self.session.evaluate(
            [1, 2, 3],
            PredicateSpec(name="recovered", kind="always_false"),
            verifier=self.verifier,
        )

        self.assertEqual(failed_context.status, "verification_failed")
        self.assertFalse(failed_context.proof.kernel_clean)
        self.assertEqual(failed_context.left.count, 3)
        self.assertEqual(good_context.status, "verified")
        self.assertTrue(good_context.proof.kernel_clean)
        self.assertEqual(len(self.session.contexts), 2)


@unittest.skipUnless(lean_environment() is not None, "Prebuilt Lean REPL is not available.")
class RealLeanDualChannelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        repl, lake = lean_environment()  # type: ignore[misc]
        config = LeanREPLConfig(
            local_repl_path=repl,
            build_repl=False,
            lake_path=lake,
            verbose=False,
        )
        cls.verifier = LeanProofVerifier(config=config, timeout=60.0)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.verifier.close()

    def test_real_lean_proves_small_partition_and_context_reference(self) -> None:
        session = DualChannelSession(name="real-small")
        condition = PartitionCondition(
            name="even",
            predicate=lambda value: value % 2 == 0,
            expression="x % 2 == 0",
            lean_expression="fun (x : Nat) => x % 2 == 0",
            lean_type="Nat",
        )
        context = session.evaluate([0, 1, 2, 3, 4, 5], condition, verifier=self.verifier)
        followup = session.add_accepted_reference(
            context.context_id,
            declaration_name="real_same_name_claim",
            verifier=self.verifier,
        )

        self.assertEqual(context.claim_status, "accepted")
        self.assertTrue(context.proof.kernel_clean, context.proof.error)
        self.assertEqual(context.left.values, [0, 2, 4])
        self.assertEqual(context.right.values, [1, 3, 5])
        self.assertTrue(all(check.passed for check in context.proof.checks))
        self.assertEqual(followup.status, "accepted")
        self.assertTrue(followup.proof.kernel_clean)

    def test_200_inputs_performance_evidence_and_fresh_process_verification(self) -> None:
        session = DualChannelSession(name="real-200")
        inputs = [position % 20 for position in range(200)]
        condition = PredicateSpec(name="same_size", kind="lt", value=10)
        started = time.perf_counter()
        context = session.evaluate(inputs, condition, verifier=self.verifier)
        elapsed = time.perf_counter() - started

        self.assertLess(elapsed, 15.0)
        self.assertTrue(context.proof.kernel_clean, context.proof.error)
        self.assertEqual(context.left.count, 100)
        self.assertEqual(context.right.count, 100)
        self.assertLess(context.duration_seconds, 15.0)

        with tempfile.TemporaryDirectory() as temporary:
            evidence = Path(temporary) / "evidence"
            bundle = save_evidence(session, evidence)
            self.assertLess(bundle.total_bytes, 12 * 1024 * 1024)
            report = verify_evidence(evidence, timeout=60.0)
            self.assertTrue(report.passed, report.model_dump_json(indent=2))
            self.assertEqual(report.verified_count, 1)
            self.assertLess(report.duration_seconds, 15.0)


if __name__ == "__main__":
    unittest.main()
