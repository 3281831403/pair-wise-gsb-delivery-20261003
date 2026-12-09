"""Unit tests for the dependent-pack verifier."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pack_verifier import (
    EvidenceConflict,
    EvidenceLedger,
    PackVerificationError,
    PackedSegment,
    SIDE_LEFT,
    SIDE_OUT_OF_BOUNDS,
    SIDE_RIGHT,
    same_length_identity_probe,
    verify_segments,
)


class TestPackedSegment(unittest.TestCase):
    def test_empty_segment_has_zero_length_proof(self):
        segment = PackedSegment("empty", (), 0)
        self.assertTrue(segment.length_proof_verified)
        self.assertTrue(segment.is_empty)
        self.assertEqual(segment.observed_length, 0)

    def test_declared_length_must_match_values(self):
        with self.assertRaises(PackVerificationError):
            PackedSegment("bad", (1, 2), 3)

    def test_content_key_is_not_the_length(self):
        left = PackedSegment("a", (7, 7, 0, 9), 4)
        right = PackedSegment("b", (7, 7, 0, 8), 4)
        self.assertNotEqual(left.content_key, right.content_key)


class TestPositions(unittest.TestCase):
    def test_two_nonempty_segments(self):
        report = verify_segments([("left", [4, 9]), ("right", [9, 2])])
        self.assertTrue(report.all_verified)
        self.assertEqual(report.total_length, 4)
        self.assertEqual(report.lookup(0).segment_id, "left")
        self.assertEqual(report.lookup(1).segment_id, "left")
        self.assertEqual(report.lookup(1).local_index, 1)
        self.assertEqual(report.lookup(2).segment_id, "right")
        self.assertEqual(report.lookup(2).local_index, 0)
        self.assertEqual(report.lookup(3).segment_id, "right")

    def test_same_boundary_value_is_separated_by_index(self):
        report = verify_segments([("left", [4, 9]), ("right", [9, 2])])
        left = report.lookup(1)
        right = report.lookup(2)
        self.assertEqual(left.value, right.value)
        self.assertEqual(left.segment_id, "left")
        self.assertEqual(right.segment_id, "right")
        self.assertIn(
            "boundary",
            [check.kind for check in report.boundary_checks],
        )

    def test_empty_right_keeps_left_reads_and_tail_unavailable(self):
        report = verify_segments([("left", [4, 9]), ("right", [])])
        self.assertTrue(report.all_verified)
        self.assertEqual(report.lookup(1).status, SIDE_LEFT)
        self.assertTrue(report.lookup(1).readable)
        self.assertEqual(report.lookup(2).status, SIDE_OUT_OF_BOUNDS)
        self.assertFalse(report.lookup(2).readable)

    def test_empty_left_moves_all_legal_indices_right(self):
        report = verify_segments([("left", []), ("right", [9, 2])])
        self.assertTrue(report.all_verified)
        self.assertEqual(report.lookup(0).status, SIDE_RIGHT)
        self.assertEqual(report.lookup(1).status, SIDE_RIGHT)
        self.assertEqual(report.lookup(2).status, SIDE_OUT_OF_BOUNDS)

    def test_empty_tail_reports_out_of_bounds(self):
        report = verify_segments([("left", []), ("right", [])])
        self.assertTrue(report.all_verified)
        self.assertEqual(report.total_length, 0)
        self.assertEqual(report.lookup(0).status, SIDE_OUT_OF_BOUNDS)

    def test_generic_values_and_negative_index(self):
        report = verify_segments([("left", ["a", "b"]), ("right", ["c"])])
        self.assertTrue(report.all_verified)
        self.assertEqual(report.lookup(1).value, "b")
        self.assertEqual(report.lookup(2).value, "c")
        self.assertTrue(report.lookup(-1).out_of_bounds)


class TestIdentityAndFailureIsolation(unittest.TestCase):
    def test_same_length_does_not_identify_record(self):
        probe = same_length_identity_probe()
        self.assertTrue(probe["same_declared_length"])
        self.assertTrue(probe["different_content_keys"])
        self.assertTrue(probe["cross_record_recall_rejected"])
        self.assertTrue(probe["end_out_of_bounds"])

    def test_evidence_ledger_refuses_replacement(self):
        report = verify_segments([("a", [1, 2]), ("b", [3, 4])])
        ledger = EvidenceLedger()
        ledger.confirm(report.verdict_for("a"))
        ledger.confirm(report.verdict_for("b"))
        with self.assertRaises(EvidenceConflict):
            ledger.recall("a", report.verdict_for("b").content_key)
        with self.assertRaises(KeyError):
            ledger.recall("missing")

    def test_bad_length_failure_isolated(self):
        report = verify_segments(
            [("good", [1, 2]), ("bad", [3, 4, 5]), ("good2", [6])],
            declared_lengths={"bad": 2},
        )
        self.assertFalse(report.all_verified)
        self.assertTrue(report.failure_isolated)
        self.assertTrue(report.verdict_for("good").verified)
        self.assertTrue(report.verdict_for("good2").verified)
        self.assertFalse(report.verdict_for("bad").verified)
        self.assertIn("does not match", report.verdict_for("bad").diagnosis)
        self.assertEqual(report.lookup(0).value, 1)
        self.assertEqual(report.lookup(2).value, 6)

    def test_duplicate_id_and_malformed_values_are_diagnosed(self):
        report = verify_segments(
            [("a", [1]), ("a", [2]), ("b", "not-a-list")],  # type: ignore[list-item]
        )
        self.assertTrue(report.verdict_for("a").verified)
        self.assertTrue(
            any("already registered" in verdict.diagnosis for verdict in report.invalid_verdicts)
        )
        self.assertFalse(report.verdict_for("b").verified)
        self.assertIn("list or tuple", report.verdict_for("b").diagnosis)
        self.assertTrue(report.failure_isolated)

    def test_re_segmentation_preserves_values_and_total(self):
        records = [0, 1, 2, 3, 4]
        whole = verify_segments([("whole", records)])
        split = verify_segments([("left", records[:2]), ("right", records[2:])])
        self.assertEqual(whole.merged_values, split.merged_values)
        self.assertEqual(whole.total_length, split.total_length)
        self.assertEqual(whole.declared_total, split.declared_total)
        self.assertTrue(whole.all_verified)
        self.assertTrue(split.all_verified)


if __name__ == "__main__":
    unittest.main()
