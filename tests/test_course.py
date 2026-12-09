import time
import unittest
from dataclasses import replace

from lean_interact import Candidate, Course, CourseEntry, Declaration
from lean_interact.course import (
    EVIDENCE_LIMIT_BYTES,
    filter_order_facts,
    filter_sequence,
    order_facts,
    verify_candidate,
)


class TestOrderPreservingFilter(unittest.TestCase):
    def test_duplicates_keep_original_positions(self):
        first = filter_sequence(
            [3, 8, 5, 8, 9],
            lambda value: value == 8,
            filter_id="keep-eights",
            source_id="original",
        )
        second = filter_sequence(
            [8, 5, 3, 8, 9],
            lambda value: value == 8,
            filter_id="keep-eights",
            source_id="sampled",
        )

        self.assertEqual(first.values, (8, 8))
        self.assertEqual(second.values, (8, 8))
        self.assertEqual(first.indices, (1, 3))
        self.assertEqual(second.indices, (0, 3))
        self.assertNotEqual(first.source_id, second.source_id)

    def test_extra_values_can_filter_to_an_empty_sequence(self):
        filtered = filter_sequence([1, 2, 3], lambda value: value > 10, filter_id="large")
        self.assertEqual(filtered.values, ())
        self.assertEqual(filtered.indices, ())

        decision = verify_candidate(filtered, [])
        self.assertTrue(decision.accepted)
        self.assertEqual(decision.reason, "empty")

    def test_filter_predicate_can_use_original_positions(self):
        filtered = filter_sequence([3, 8, 5, 8], lambda value, index: index % 2 == 1, filter_id="odd-positions")
        self.assertEqual(filtered.values, (8, 8))
        self.assertEqual(filtered.indices, (1, 3))

    def test_order_facts_survive_the_same_filter(self):
        original = filter_sequence([8, 1, 9, 2, 8], filter_id="all")
        facts = order_facts(original, transitive=True)
        retained = filter_sequence(original, lambda value: value == 8)
        surviving = filter_order_facts(facts, retained)

        self.assertEqual(len(surviving), 1)
        self.assertEqual(surviving[0].before.index, 0)
        self.assertEqual(surviving[0].after.index, 4)
        self.assertEqual(surviving[0].filter_key, retained.filter_key)


class TestCandidateVerification(unittest.TestCase):
    def test_duplicate_candidate_can_match_any_legal_appearance(self):
        expected = filter_sequence(
            [1, 8, 2, 8, 3],
            lambda value: value == 8,
            filter_id="keep-eights",
        )
        candidate = Candidate(samples=(expected.samples[1], expected.samples[0]))

        decision = verify_candidate(expected, candidate)

        self.assertTrue(decision.accepted)
        self.assertEqual(decision.candidate_values, (8, 8))
        self.assertEqual(decision.expected_positions, (1, 3))
        self.assertEqual(decision.candidate_positions, (3, 1))

    def test_swapped_distinct_samples_report_the_conflict(self):
        expected = filter_sequence([8, 9], filter_id="all")
        decision = verify_candidate(expected, [9, 8])

        self.assertFalse(decision.accepted)
        self.assertEqual(decision.reason, "order_conflict")
        self.assertEqual(len(decision.conflicts), 1)
        conflict = decision.conflicts[0]
        self.assertEqual(conflict.expected_before.index, 0)
        self.assertEqual(conflict.expected_after.index, 1)
        self.assertIn("8@0 before 9@1", conflict.message)

    def test_missing_and_extra_values_are_distinct_failures(self):
        expected = filter_sequence([8, 9], filter_id="all")

        missing = verify_candidate(expected, [8])
        self.assertFalse(missing.accepted)
        self.assertEqual(missing.reason, "missing_values")

        replacement = verify_candidate(expected, [8, 10])
        self.assertFalse(replacement.accepted)
        self.assertEqual(replacement.reason, "value_mismatch")
        self.assertIn("missing 9", replacement.message)


class TestCourseAudit(unittest.TestCase):
    def test_entry_lists_accepted_and_rejected_candidates_separately(self):
        entry = CourseEntry(
            [8, 9],
            lambda value: True,
            entry_id="exercise",
            filter_id="all",
        )
        entry.add_candidate(Candidate([8, 9], candidate_id="accepted"))
        entry.add_candidate(Candidate([9, 8], candidate_id="rejected"))

        self.assertEqual([decision.candidate_id for decision in entry.accepted], ["accepted"])
        self.assertEqual([decision.candidate_id for decision in entry.rejected], ["rejected"])

    def test_stale_order_fact_is_rejected_but_existing_relation_survives(self):
        entry = CourseEntry([8, 9], lambda value: True, entry_id="current", filter_id="all")
        fact = order_facts(entry.filtered)[0]

        accepted = entry.establish_relation(fact)
        self.assertTrue(accepted.accepted)
        self.assertEqual(len(entry.relation_facts), 1)

        stale = entry.check_declaration(replace(fact, filter_key="another-filter"))
        self.assertFalse(stale.accepted)
        self.assertEqual(stale.reason, "scope_mismatch")
        self.assertEqual(len(entry.relation_facts), 1)

    def test_same_filtered_values_keep_separate_owner_state(self):
        first = CourseEntry([8, 8], lambda value: value == 8, entry_id="first", filter_id="keep-eights")
        second = CourseEntry([2, 8, 9, 8], lambda value: value == 8, entry_id="second", filter_id="keep-eights")

        self.assertEqual(first.filtered.values, second.filtered.values)
        first_decision = first.add_candidate([8, 8])
        self.assertTrue(first_decision.accepted)

        second_decision = second.add_candidate([9, 8, 8])
        self.assertFalse(second_decision.accepted)
        self.assertEqual(len(first.accepted_candidates), 1)
        self.assertEqual(len(second.accepted_candidates), 0)

    def test_failed_entry_does_not_revoke_another_entries_relation(self):
        first = CourseEntry([8, 8], lambda value: value == 8, entry_id="first", filter_id="keep-eights")
        second = CourseEntry([2, 8, 9, 8], lambda value: value == 8, entry_id="second", filter_id="keep-eights")
        first.establish_relation(order_facts(first.filtered)[0])
        bound_fact = first.relation_facts[0]

        rejected = second.check_declaration(bound_fact)
        self.assertFalse(rejected.accepted)
        self.assertEqual(rejected.reason, "scope_mismatch")
        self.assertEqual(len(first.relation_facts), 1)

    def test_course_aggregates_results_without_merging_entries(self):
        course = Course()
        first = course.open_entry([8, 8], lambda value: value == 8, entry_id="first", filter_id="eights")
        second = course.open_entry([8, 9], lambda value: value == 8, entry_id="second", filter_id="eights")
        course.submit("first", [8, 8])
        course.submit("second", [9])

        self.assertEqual(len(course.accepted_candidates("first")), 1)
        self.assertEqual(len(course.rejected_candidates("second")), 1)
        self.assertEqual(len(course.accepted_candidates()), 1)
        self.assertEqual(len(course.rejected_candidates()), 1)

    def test_large_local_batch_is_bounded(self):
        entry = CourseEntry([8, 9], lambda value: True, entry_id="batch", filter_id="all")
        candidates = [Candidate([8, 9], candidate_id=f"candidate-{index}") for index in range(200)]

        started = time.perf_counter()
        result = entry.verify_batch(candidates)
        elapsed = time.perf_counter() - started

        self.assertEqual(len(result.decisions), 200)
        self.assertEqual(len(result.accepted), 200)
        self.assertLess(elapsed, 12.0)
        self.assertLess(result.evidence_bytes, EVIDENCE_LIMIT_BYTES)

    def test_large_declaration_batch_is_bounded(self):
        entry = CourseEntry([8, 9], lambda value: True, entry_id="declarations", filter_id="all")
        facts = order_facts(entry.filtered, transitive=True)
        declarations = [Declaration(f"declaration-{index}", facts) for index in range(200)]

        started = time.perf_counter()
        result = entry.verify_declarations(declarations)
        elapsed = time.perf_counter() - started

        self.assertEqual(len(result.decisions), 200)
        self.assertEqual(len(result.accepted), 200)
        self.assertLess(elapsed, 12.0)
        self.assertLess(result.evidence_bytes, EVIDENCE_LIMIT_BYTES)


if __name__ == "__main__":
    unittest.main()

