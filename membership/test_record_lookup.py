r"""Tests for the tri-state record lookup.

Run from the repository root::

    python membership/test_record_lookup.py
"""

import os
import sys
import time
import tracemalloc
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from record_lookup import (  # noqa: E402
    Record,
    Verdict,
    combine,
    lookup,
    lookup_across,
    lookup_many,
    supported_premises,
)


class SingleRecordTests(unittest.TestCase):
    def test_three_distinct_numbers(self):
        record = Record.of([1, 2, 3])
        self.assertEqual(lookup(2, record), Verdict.HIT)
        self.assertEqual(lookup(9, record), Verdict.MISS)

    def test_empty_complete_record_is_a_real_miss(self):
        record = Record.of([])
        self.assertEqual(lookup(0, record), Verdict.MISS)

    def test_incomplete_record_is_unknown_not_false(self):
        record = Record.of([], complete=False)
        self.assertEqual(lookup(0, record), Verdict.UNKNOWN)

    def test_repeated_zero_hits_but_other_number_misses(self):
        record = Record.of([0, 0, 1])
        self.assertEqual(lookup(0, record), Verdict.HIT)
        self.assertEqual(lookup(7, record), Verdict.MISS)

    def test_incomplete_record_still_reports_hits(self):
        record = Record.of([5, 5], complete=False)
        self.assertEqual(lookup(5, record), Verdict.HIT)
        self.assertEqual(lookup(6, record), Verdict.UNKNOWN)


class CombineTests(unittest.TestCase):
    def test_hit_survives_a_miss_in_the_other_record(self):
        left = Record.of([0, 0, 1])
        right = Record.of([2, 3])
        self.assertEqual(lookup_across(0, [right, left]), Verdict.HIT)
        self.assertEqual(lookup_across(0, [left, right]), Verdict.HIT)

    def test_two_complete_misses_combine_into_miss(self):
        records = [Record.of([1]), Record.of([2])]
        self.assertEqual(lookup_across(9, records), Verdict.MISS)

    def test_unknown_is_never_mislabelled_as_miss(self):
        records = [Record.of([1]), Record.of([2], complete=False)]
        self.assertEqual(lookup_across(9, records), Verdict.UNKNOWN)

    def test_no_records_means_no_evidence(self):
        self.assertEqual(lookup_across(3, []), Verdict.UNKNOWN)

    def test_combine_directly(self):
        self.assertEqual(combine(Verdict.MISS, Verdict.HIT), Verdict.HIT)
        self.assertEqual(combine(Verdict.HIT, Verdict.UNKNOWN), Verdict.HIT)
        self.assertEqual(combine(Verdict.MISS, Verdict.UNKNOWN),
                         Verdict.UNKNOWN)
        self.assertEqual(combine(Verdict.MISS, Verdict.MISS), Verdict.MISS)


class BatchTests(unittest.TestCase):
    def test_order_is_preserved_with_repeated_queries(self):
        records = [Record.of([0, 0, 1]), Record.of([2], complete=False)]
        queries = [7, 0, 7, 3, 0]
        results = lookup_many(queries, records)
        self.assertEqual([number for number, _ in results], queries)
        self.assertEqual([verdict for _, verdict in results], [
            Verdict.UNKNOWN,
            Verdict.HIT,
            Verdict.UNKNOWN,
            Verdict.UNKNOWN,
            Verdict.HIT,
        ])

    def test_supported_premises_drops_only_unknowns(self):
        records = [Record.of([0, 0, 1])]
        results = supported_premises([0, 7, 1], records)
        self.assertEqual(results, [
            (0, Verdict.HIT),
            (7, Verdict.MISS),
            (1, Verdict.HIT),
        ])

    def test_two_hundred_records_performance_budget(self):
        records = [Record.of((i, i + 1)) for i in range(200)]
        queries = list(range(200))

        started = time.perf_counter()
        tracemalloc.start()
        try:
            results = lookup_many(queries, records)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        elapsed = time.perf_counter() - started

        self.assertEqual(len(results), 200)
        self.assertEqual([number for number, _ in results], queries)
        self.assertLess(elapsed, 10.0)
        self.assertLess(peak, 16 * 1024 * 1024)


if __name__ == "__main__":
    unittest.main(verbosity=2)
