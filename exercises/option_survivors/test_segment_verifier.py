"""Unit tests for the option-survivors segment verifier."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from segment_verifier import SegmentVerifier, survivors, verify_segments


class TestSurvivors(unittest.TestCase):
    def test_missing_ignored_but_recorded_zero_kept(self):
        self.assertEqual(survivors([None, 0, 1, None, 0]), [0, 1, 0])
        self.assertEqual(survivors([0, None, 0]), [0, 0])

    def test_only_missing_leaves_empty(self):
        self.assertEqual(survivors([None, None]), [])
        self.assertEqual(survivors([]), [])

    def test_repeated_values_keep_every_occurrence(self):
        self.assertEqual(survivors([7, 7, None, 7]), [7, 7, 7])


class TestSegmentReports(unittest.TestCase):
    def test_count_and_order_reported_separately(self):
        report = verify_segments(
            0,
            [("a", [1, 0]), ("b", [0, 2])],
            expectations={"a": (1, [1, 0]), "b": (1, [0, 2])},
        )
        self.assertTrue(report.all_verified)
        self.assertEqual(report.total_count, 2)
        self.assertEqual(report.flattened_count, 2)

    def test_swapped_segments_keep_count_change_order(self):
        forward = verify_segments(0, [("a", [1, 0]), ("b", [0, 2])])
        swapped = verify_segments(0, [("b", [0, 2]), ("a", [1, 0])])
        self.assertEqual(forward.total_count, swapped.total_count)
        self.assertNotEqual(forward.ordered_survivors, swapped.ordered_survivors)
        self.assertEqual(forward.ordered_survivors, (1, 0, 0, 2))
        self.assertEqual(swapped.ordered_survivors, (0, 2, 1, 0))

    def test_missing_does_not_inflate_zero_count(self):
        report = verify_segments(
            0,
            [("with-missing", [None, None, 0, None])],
            expectations={"with-missing": (1, [0])},
        )
        self.assertTrue(report.all_verified)
        self.assertEqual(report.verdict_for("with-missing").observed_count, 1)

    def test_count_mismatch_and_order_mismatch_are_independent(self):
        report = verify_segments(
            0,
            [("count-bad", [0]), ("order-bad", [1, 0])],
            expectations={"count-bad": (5, [0]), "order-bad": (1, [0, 1])},
        )
        count_bad = report.verdict_for("count-bad")
        order_bad = report.verdict_for("order-bad")
        self.assertFalse(count_bad.count_verified)
        self.assertTrue(count_bad.order_verified)
        self.assertTrue(order_bad.count_verified)
        self.assertFalse(order_bad.order_verified)
        self.assertIn("count mismatch", count_bad.diagnosis)
        self.assertIn("order mismatch", order_bad.diagnosis)
        self.assertFalse(report.all_verified)

    def test_failed_segment_keeps_own_diagnosis(self):
        report = verify_segments(
            0,
            [("good", [0]), ("bad", [0])],
            expectations={"good": (1, [0]), "bad": (9, [0])},
        )
        self.assertTrue(report.verdict_for("good").verified)
        self.assertFalse(report.verdict_for("bad").verified)
        self.assertEqual(report.verdict_for("good").diagnosis, "")
        self.assertNotEqual(report.verdict_for("bad").diagnosis, "")
        self.assertFalse(report.all_verified)

    def test_evidence_attribution_by_id_not_content(self):
        report = verify_segments(0, [("a", [0, 0]), ("b", [0, 0])])
        self.assertIs(report.verdict_for("a"), report.verdicts[0])
        self.assertIs(report.verdict_for("b"), report.verdicts[1])
        with self.assertRaises(KeyError):
            report.verdict_for("missing-id")

    def test_malformed_segment_does_not_corrupt_total(self):
        verifier = SegmentVerifier(target=0)
        good = verifier.check_segment("good", [0])
        bad = verifier.check_segment("bad", "not-a-list")  # type: ignore[arg-type]
        self.assertTrue(good.verified)
        self.assertFalse(bad.verified)
        report = verifier.report()
        self.assertEqual(report.total_count, 1)
        self.assertEqual(report.ordered_survivors, (0,))
        self.assertFalse(report.all_verified)

    def test_re_segmentation_preserves_total_count(self):
        records = [0, None, 1, 0, None, 7, 0]
        first = verify_segments(0, [("one", records)])
        second = verify_segments(
            0,
            [("left", records[:3]), ("mid", records[3:5]), ("right", records[5:])],
        )
        self.assertEqual(first.total_count, second.total_count)
        self.assertEqual(first.ordered_survivors, second.ordered_survivors)


if __name__ == "__main__":
    unittest.main()
