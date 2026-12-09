import json
import unittest

import pyrtl
from pyrtl.write_conflicts import (
    SourceLocation,
    WriteConflictAnalyzer,
    WriteConflictError,
    analyze_write_conflicts,
    check_write_conflicts,
)


class TestWriteConflictAnalysis(unittest.TestCase):
    def setUp(self):
        pyrtl.reset_working_block()
        self.mode = pyrtl.Input(bitwidth=2, name="mode")
        self.marker = pyrtl.Input(bitwidth=4, name="marker")
        self.active_mode = self.mode == 1

    def sampling_condition(self, *, inclusive_boundary=False):
        low = self.marker <= 8 if inclusive_boundary else self.marker < 8
        return self.active_mode & low

    def self_test_condition(self, *, equivalent_mode=False):
        if equivalent_mode:
            mode_active = self.mode[0] & ~self.mode[1]
        else:
            mode_active = self.active_mode
        return mode_active & (self.marker >= 8)

    def test_disjoint_ranges_are_proved_exclusive(self):
        report = analyze_write_conflicts(
            [
                pyrtl.WriteCandidate(self.sampling_condition(), name="sampling"),
                pyrtl.WriteCandidate(self.self_test_condition(), name="self_test"),
            ]
        )
        self.assertEqual(report.status, "exclusive")
        self.assertFalse(report.has_conflict)
        self.assertEqual(report.findings, [])
        self.assertEqual(report.unknown_indices, [])

    def test_same_mode_written_with_different_boolean_expressions(self):
        report = analyze_write_conflicts(
            [
                self.sampling_condition(),
                self.self_test_condition(equivalent_mode=True),
            ]
        )
        self.assertFalse(report.has_conflict, report.to_dict())

    def test_boundary_overlap_returns_replayable_witness_and_locations(self):
        report = analyze_write_conflicts(
            [
                pyrtl.WriteCandidate(
                    self.sampling_condition(inclusive_boundary=True),
                    name="sampling",
                    location=SourceLocation(
                        filename="sampling.py", lineno=12, function="sample"
                    ),
                ),
                pyrtl.WriteCandidate(
                    self.self_test_condition(equivalent_mode=True),
                    name="self_test",
                    location=SourceLocation(
                        filename="self_test.py", lineno=34, function="selftest"
                    ),
                ),
            ]
        )
        self.assertEqual(report.status, "conflict")
        self.assertEqual(len(report.findings), 1)
        finding = report.findings[0]
        self.assertEqual(finding.indices, (0, 1))
        witness = finding.counterexample
        self.assertTrue(witness.verified)
        self.assertEqual(witness.inputs, {"mode": 1, "marker": 8})
        self.assertEqual(
            [location.filename for location in finding.locations],
            ["sampling.py", "self_test.py"],
        )
        json.dumps(report.to_dict())

        replay = witness.replay()
        self.assertEqual(replay.inspect("mode"), 1)
        self.assertEqual(replay.inspect("marker"), 8)

        with self.assertRaises(WriteConflictError) as raised:
            check_write_conflicts(
                [
                    self.sampling_condition(inclusive_boundary=True),
                    self.self_test_condition(),
                ]
            )
        self.assertIsNotNone(raised.exception.report)
        self.assertEqual(
            raised.exception.counterexample.inputs,
            {"mode": 1, "marker": 8},
        )

    def test_address_equality_distinguishes_memory_locations(self):
        memory = pyrtl.MemBlock(bitwidth=2, addrwidth=4, name="address_memory")
        address_zero = pyrtl.Const(0, bitwidth=4)
        address_one = pyrtl.Const(1, bitwidth=4)
        different_addresses = [
            pyrtl.WriteCandidate(
                self.active_mode, target=memory, address=address_zero
            ),
            pyrtl.WriteCandidate(
                self.active_mode, target=memory, address=address_one
            ),
        ]
        address_report = analyze_write_conflicts(
            different_addresses, consider_addresses=True
        )
        self.assertFalse(address_report.has_conflict, address_report.to_dict())

        enable_report = analyze_write_conflicts(different_addresses)
        self.assertTrue(enable_report.has_conflict)

        same_address = [
            pyrtl.WriteCandidate(
                self.sampling_condition(inclusive_boundary=True),
                target=memory,
                address=self.marker,
            ),
            pyrtl.WriteCandidate(
                self.self_test_condition(), target=memory, address=self.marker
            ),
        ]
        same_report = analyze_write_conflicts(
            same_address, consider_addresses=True
        )
        self.assertEqual(same_report.status, "conflict")
        witness = same_report.findings[0].counterexample
        self.assertTrue(witness.verified)
        self.assertEqual(witness.inputs["marker"], 8)
        self.assertEqual(witness.address_values["marker"], 8)

    def test_three_way_overlap_has_multiway_finding(self):
        conditions = [
            self.active_mode & (self.marker <= 9),
            self.active_mode & (self.marker >= 8),
            self.active_mode & (self.marker[0] == 0) & (self.marker >= 8),
        ]
        report = analyze_write_conflicts(conditions)
        multiway = [
            finding
            for finding in report.findings
            if finding.kind == "multiway" and finding.indices == (0, 1, 2)
        ]
        self.assertEqual(len(multiway), 1)
        self.assertEqual(multiway[0].counterexample.inputs["marker"], 8)
        self.assertTrue(multiway[0].counterexample.verified)

    def test_unreachable_branch_has_clear_result(self):
        unreachable = self.active_mode & (self.marker == 0) & (self.marker == 1)
        report = analyze_write_conflicts([unreachable, self.self_test_condition()])
        self.assertEqual(report.unreachable_indices, [0])
        self.assertFalse(report.has_conflict)
        self.assertEqual(report.status, "exclusive")

    def test_unprovable_or_limited_analysis_is_reported(self):
        report = analyze_write_conflicts(
            [self.sampling_condition(), self.self_test_condition()],
            node_limit=1,
        )
        self.assertEqual(report.status, "unknown")
        self.assertTrue(report.unknown_indices)
        self.assertTrue(report.notes)

    def test_analyzer_facade(self):
        analyzer = WriteConflictAnalyzer()
        analyzer.add_write(self.sampling_condition(), name="sampling")
        analyzer.add_write(self.self_test_condition(), name="self_test")
        report = analyzer.analyze()
        self.assertFalse(report.has_conflict)


class TestConditionalIntegration(unittest.TestCase):
    def setUp(self):
        pyrtl.reset_working_block()
        self.mode = pyrtl.Input(bitwidth=2, name="mode")
        self.marker = pyrtl.Input(bitwidth=4, name="marker")

    def build_disjoint_design(self):
        self.status = pyrtl.Register(bitwidth=2, name="status")
        active = self.mode == 1
        low = active & (self.marker < 8)
        high = active & (self.marker >= 8)
        with pyrtl.conditional_assignment:
            with low:
                self.status.next |= 1
            with pyrtl.otherwise:
                pass
            with high:
                self.status.next |= 2
        return low, high

    def test_semantically_exclusive_independent_writes_generate_waveform(self):
        self.build_disjoint_design()
        for marker_value in range(16):
            simulation = pyrtl.Simulation(tracer=None)
            inputs = {"mode": 1, "marker": marker_value}
            simulation.step(inputs)
            simulation.step(inputs)
            expected = 1 if marker_value < 8 else 2
            self.assertEqual(simulation.inspect(self.status), expected, marker_value)

        retained = pyrtl.Simulation(
            register_value_map={self.status: 3}, tracer=None
        )
        retained.step({"mode": 0, "marker": 0})
        retained.step({"mode": 0, "marker": 0})
        self.assertEqual(retained.inspect(self.status), 3)

    def test_overlapping_independent_writes_raise_with_user_locations(self):
        status = pyrtl.Register(bitwidth=2, name="status")
        active = self.mode == 1
        low = active & (self.marker <= 8)
        high = active & (self.marker >= 8)
        with self.assertRaises(WriteConflictError) as raised:
            with pyrtl.conditional_assignment:
                with low:
                    status.next |= 1
                with pyrtl.otherwise:
                    pass
                with high:
                    status.next |= 2

        error = raised.exception
        self.assertIsNotNone(error.report)
        self.assertEqual(
            error.counterexample.inputs, {"mode": 1, "marker": 8}
        )
        locations = error.locations
        self.assertEqual(len(locations), 2)
        self.assertTrue(all(location.lineno > 0 for location in locations))
        self.assertTrue(
            all(
                "test_write_conflicts.py" in location.filename
                for location in locations
            )
        )
        replay = error.counterexample.replay()
        self.assertEqual(replay.inspect("marker"), 8)

    def test_ordinary_ordered_branches_keep_priority(self):
        output = pyrtl.Output(bitwidth=2, name="ordered_output")
        with pyrtl.conditional_assignment:
            with self.marker <= 8:
                output |= 1
            with self.marker >= 8:
                output |= 2

        simulation = pyrtl.Simulation(tracer=None)
        for marker_value, expected in [(7, 1), (8, 1), (9, 2), (15, 2)]:
            simulation.step({"mode": 1, "marker": marker_value})
            self.assertEqual(simulation.inspect(output), expected, marker_value)

    def test_memory_ranges_to_same_marker_address(self):
        memory = pyrtl.MemBlock(
            bitwidth=2, addrwidth=4, name="marker_memory", max_write_ports=1
        )
        active = self.mode == 1
        low = active & (self.marker < 8)
        high = active & (self.marker >= 8)
        with pyrtl.conditional_assignment:
            with low:
                memory[self.marker] |= 1
            with pyrtl.otherwise:
                pass
            with high:
                memory[self.marker] |= 2

        simulation = pyrtl.Simulation(tracer=None)
        for marker_value in range(16):
            simulation.step({"mode": 1, "marker": marker_value})
        memory_values = simulation.inspect_mem(memory)
        for marker_value in range(16):
            expected = 1 if marker_value < 8 else 2
            self.assertEqual(memory_values[marker_value], expected)

    def test_third_incremental_write_refreshes_netlist_index(self):
        status = pyrtl.Register(bitwidth=2, name="status")
        with self.assertRaises(WriteConflictError) as raised:
            with pyrtl.conditional_assignment:
                with (self.mode == 1) & (self.marker < 8):
                    status.next |= 1
                with pyrtl.otherwise:
                    pass
                with (self.mode == 1) & (self.marker >= 8):
                    status.next |= 2
                with pyrtl.otherwise:
                    pass
                with (self.mode == 1) & (self.marker <= 8):
                    status.next |= 3

        self.assertEqual(
            raised.exception.counterexample.inputs["mode"], 1
        )
        self.assertIn(
            raised.exception.counterexample.inputs["marker"], range(9)
        )


if __name__ == "__main__":
    unittest.main()
