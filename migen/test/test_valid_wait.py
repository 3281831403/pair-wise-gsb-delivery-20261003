import unittest

from migen import *
from migen.genlib.misc import ValidWaitTimer


class ValidWaitTimerCase(unittest.TestCase):
    def run_stream(self, target, cycles):
        dut = ValidWaitTimer(target)
        observed = []

        def sample():
            return ((yield dut.done), (yield dut.count))

        def gen():
            yield dut.valid.eq(0)
            yield dut.enable.eq(1)
            yield
            for cycle in cycles:
                yield dut.valid.eq(cycle.get("valid", 0))
                yield dut.enable.eq(cycle.get("enable", 1))
                yield dut.start.eq(cycle.get("start", 0))
                yield dut.abort.eq(cycle.get("abort", 0))
                yield dut.ack.eq(cycle.get("ack", 0))
                yield
                observed.append((yield from sample()))
            yield dut.valid.eq(0)
            yield dut.enable.eq(1)
            yield dut.start.eq(0)
            yield dut.abort.eq(0)
            yield dut.ack.eq(0)
            yield
            observed.append((yield from sample()))

        run_simulation(dut, gen())
        # Generator reads are committed at the following clock edge, so the
        # first observation is the idle cycle before the pattern begins.
        return observed[1:]

    def test_continuous_input_keeps_original_latency(self):
        seen = self.run_stream(4, [{"valid": 1} for _ in range(6)])
        self.assertEqual(seen, [
            (0, 1),
            (0, 2),
            (0, 3),
            (1, 4),
            (1, 4),
            (1, 4),
        ])

    def test_gaps_do_not_advance_or_forget(self):
        valid = [1, 0, 0, 1, 0, 1, 0]
        seen = self.run_stream(3, [{"valid": v} for v in valid])
        self.assertEqual(seen, [
            (0, 1),
            (0, 1),
            (0, 1),
            (0, 2),
            (0, 2),
            (1, 3),
            (1, 3),
        ])

    def test_same_number_of_valid_samples_has_same_completion(self):
        a = self.run_stream(
            5, [{"valid": v} for v in [1, 1, 0, 0, 1, 1, 0, 1, 0, 0]])
        b = self.run_stream(
            5, [{"valid": v} for v in [1, 0, 1, 0, 0, 0, 1, 0, 1, 1]])
        self.assertEqual(a[-1], (1, 5))
        self.assertEqual(b[-1], (1, 5))
        self.assertEqual(
            [i for i, (done, _) in enumerate(a) if done], [7, 8, 9])
        self.assertEqual(
            [i for i, (done, _) in enumerate(b) if done], [9])

    def test_abort_at_quota_suppresses_completion(self):
        baseline = self.run_stream(3, [{"valid": 1} for _ in range(3)])
        aborted = self.run_stream(3, [
            {"valid": 1},
            {"valid": 1},
            {"valid": 1, "abort": 1},
        ])
        self.assertEqual(baseline[2], (1, 3))
        self.assertEqual(aborted[2], (0, 0))

    def test_abort_invalidates_previous_samples(self):
        seen = self.run_stream(3, [
            {"valid": 1},
            {"valid": 1},
            {"valid": 1, "abort": 1},
            {"valid": 1},
            {"valid": 1},
            {"valid": 1},
        ])
        self.assertEqual(seen[2], (0, 0))
        self.assertEqual(seen[5], (1, 3))

    def test_completion_waits_for_consumer(self):
        seen = self.run_stream(2, [
            {"valid": 1},
            {"valid": 1},
            {"valid": 0},
            {"valid": 0},
            {"ack": 1},
            {"valid": 0},
        ])
        self.assertEqual(seen[1], (1, 2))
        self.assertEqual(seen[3], (1, 2))
        self.assertEqual(seen[5], (0, 0))

    def test_start_and_valid_same_cycle_counts_for_new_measurement(self):
        seen = self.run_stream(3, [
            {"valid": 1},
            {"valid": 1},
            {"valid": 1, "start": 1},
            {"valid": 1},
            {"valid": 1},
        ])
        self.assertEqual(seen[1], (0, 2))
        self.assertEqual(seen[2], (0, 1))
        self.assertEqual(seen[4], (1, 3))

    def test_abort_and_valid_same_cycle_does_not_count(self):
        baseline = self.run_stream(2, [
            {"valid": 1},
            {"valid": 1},
        ])
        aborted = self.run_stream(2, [
            {"valid": 1, "abort": 1},
            {"valid": 1},
        ])
        self.assertEqual(baseline[1], (1, 2))
        self.assertEqual(aborted[1], (0, 1))

    def test_enable_pauses_without_losing_partial_count(self):
        seen = self.run_stream(3, [
            {"valid": 1},
            {"valid": 1, "enable": 0},
            {"valid": 1, "enable": 0},
            {"valid": 1},
            {"valid": 1},
        ])
        self.assertEqual(seen[0], (0, 1))
        self.assertEqual(seen[2], (0, 1))
        self.assertEqual(seen[3], (0, 2))
        self.assertEqual(seen[4], (1, 3))

    def test_to_verilog(self):
        from migen.fhdl import verilog
        verilog.convert(ValidWaitTimer(17))


if __name__ == "__main__":
    unittest.main()
