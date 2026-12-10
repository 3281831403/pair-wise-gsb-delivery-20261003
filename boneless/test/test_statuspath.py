import random
import unittest
from collections import deque

from amaranth import *
from amaranth.sim import Period, Simulator

from ..gateware.statuspath import (
    ArithmeticStatusPath,
    STATUS_CONTROL_ONLY,
    STATUS_FALLING_EDGE,
    STATUS_HIGH_CHANGE,
    STATUS_RISING_EDGE,
)


def packed_status(high=0, rising=0, falling=0, control=0):
    return (
        (high << STATUS_HIGH_CHANGE)
        | (rising << STATUS_RISING_EDGE)
        | (falling << STATUS_FALLING_EDGE)
        | (control << STATUS_CONTROL_ONLY)
    )


def run_cycles(dut, steps, drain_cycles=8):
    outputs = []
    output_cycles = []
    accepted = []
    ready_history = []
    stalled = []
    canceled = []
    observations = []

    async def testbench(ctx):
        cycle = 0

        async def apply_step(step):
            ctx.set(dut.i_valid, step.get("valid", 0))
            ctx.set(dut.i_value, step.get("value", 0))
            ctx.set(dut.i_high_change, step.get("high", 0))
            ctx.set(dut.i_control_only, step.get("control", 0))
            ctx.set(dut.i_cancel, step.get("cancel", 0))
            ctx.set(dut.i_ready, step.get("ready", 0))

        for step in steps:
            await apply_step(step)

            ready = ctx.get(dut.o_ready)
            valid = ctx.get(dut.o_valid)
            accepted.append(ctx.get(dut.o_accepted))
            ready_history.append(ready)
            stalled.append(ctx.get(dut.o_stalled))
            canceled.append(ctx.get(dut.o_canceled))
            observations.append({
                "valid": valid,
                "value": ctx.get(dut.o_value),
                "status": ctx.get(dut.o_status),
                "level": ctx.get(dut.o_level),
                "pending": ctx.get(dut.o_pending),
                "full": ctx.get(dut.o_full),
            })

            if valid and step.get("ready", 0):
                outputs.append((ctx.get(dut.o_value), ctx.get(dut.o_status)))
                output_cycles.append(cycle)

            await ctx.tick()
            cycle += 1

        for _ in range(drain_cycles):
            ctx.set(dut.i_valid, 0)
            ctx.set(dut.i_value, 0)
            ctx.set(dut.i_high_change, 0)
            ctx.set(dut.i_control_only, 0)
            ctx.set(dut.i_cancel, 0)
            ctx.set(dut.i_ready, 1)

            valid = ctx.get(dut.o_valid)
            observations.append({
                "valid": valid,
                "value": ctx.get(dut.o_value),
                "status": ctx.get(dut.o_status),
                "level": ctx.get(dut.o_level),
                "pending": ctx.get(dut.o_pending),
                "full": ctx.get(dut.o_full),
            })
            if valid:
                outputs.append((ctx.get(dut.o_value), ctx.get(dut.o_status)))
                output_cycles.append(cycle)

            await ctx.tick()
            cycle += 1

    simulator = Simulator(dut)
    simulator.add_clock(Period(us=1))
    simulator.add_testbench(testbench)
    simulator.run()

    return {
        "outputs": outputs,
        "output_cycles": output_cycles,
        "accepted": accepted,
        "ready": ready_history,
        "stalled": stalled,
        "canceled": canceled,
        "observations": observations,
    }


class ArithmeticStatusPathTestCase(unittest.TestCase):
    def test_equal_values_keep_separate_status(self):
        dut = ArithmeticStatusPath(width=16, depth=4)
        result = run_cycles(dut, [
            {"value": 0x1234, "high": 0, "control": 0, "valid": 1, "ready": 0},
            {"value": 0x1234, "high": 1, "control": 1, "valid": 1, "ready": 0},
            {"valid": 0, "ready": 0},
        ], drain_cycles=4)

        self.assertEqual(result["accepted"][:2], [1, 1])
        self.assertEqual(result["outputs"], [
            (0x1234, packed_status(high=0, rising=0, falling=0, control=0)),
            (0x1234, packed_status(high=1, rising=1, falling=0, control=1)),
        ])

    def test_edges_and_control_only_are_independent(self):
        records = [
            (0x0001, 0, 0),
            (0x0002, 1, 0),
            (0x0003, 1, 1),
            (0x0004, 0, 0),
            (0x0005, 1, 1),
        ]
        steps = [
            {"value": value, "high": high, "control": control,
             "valid": 1, "ready": 1}
            for value, high, control in records
        ]
        dut = ArithmeticStatusPath(width=16, depth=8)
        result = run_cycles(dut, steps, drain_cycles=8)

        expected_status = [
            packed_status(high=0),
            packed_status(high=1, rising=1),
            packed_status(high=1, control=1),
            packed_status(falling=1),
            packed_status(high=1, rising=1, control=1),
        ]
        self.assertEqual(
            result["outputs"],
            [(value, status) for (value, _, _), status in zip(records, expected_status)],
        )

    def test_continuous_input_throughput_and_latency(self):
        count = 12
        steps = [
            {"value": index, "high": index & 1, "valid": 1, "ready": 1}
            for index in range(count)
        ]
        dut = ArithmeticStatusPath(width=16, depth=4)
        result = run_cycles(dut, steps, drain_cycles=6)

        self.assertEqual(result["accepted"][:count], [1] * count)
        self.assertEqual(len(result["outputs"]), count)
        self.assertEqual([value for value, _ in result["outputs"]], list(range(count)))
        self.assertEqual(result["output_cycles"][0], 2)
        self.assertEqual(
            result["output_cycles"],
            [cycle + 2 for cycle in range(count)],
        )

        expected_status = []
        previous_high = 0
        for index in range(count):
            high = index & 1
            expected_status.append(packed_status(
                high=high,
                rising=int(high and not previous_high),
                falling=int(not high and previous_high),
            ))
            previous_high = high
        self.assertEqual(
            [status for _, status in result["outputs"]],
            expected_status,
        )

    def test_stall_is_observable_and_head_remains_held(self):
        steps = [
            {"value": 100 + index, "high": 0, "valid": 1, "ready": 0}
            for index in range(5)
        ] + [
            {"valid": 0, "ready": 0},
            {"valid": 0, "ready": 0},
            {"valid": 0, "ready": 0},
        ]
        dut = ArithmeticStatusPath(width=16, depth=2)
        result = run_cycles(dut, steps, drain_cycles=6)

        self.assertEqual(result["accepted"], [1, 1, 1, 0, 0, 0, 0, 0])
        self.assertEqual(result["stalled"][3:5], [1, 1])
        self.assertEqual(result["canceled"], [0] * len(steps))
        self.assertTrue(all(obs["full"] for obs in result["observations"][3:8]))
        self.assertEqual(
            [obs["value"] for obs in result["observations"][3:8] if obs["valid"]],
            [100] * 5,
        )
        self.assertEqual(
            result["outputs"],
            [(100, 0), (101, 0), (102, 0)],
        )

    def test_cancel_pending_keeps_committed_entries(self):
        steps = [
            {"value": 10, "high": 0, "valid": 1, "ready": 0},
            {"value": 20, "high": 1, "valid": 1, "ready": 0},
            {"value": 30, "high": 0, "valid": 1, "ready": 0},
            {"valid": 0, "cancel": 1, "ready": 0},
            {"valid": 0, "cancel": 0, "ready": 0},
        ]
        dut = ArithmeticStatusPath(width=16, depth=2)
        result = run_cycles(dut, steps, drain_cycles=6)

        self.assertEqual(result["canceled"][3], 1)
        self.assertEqual(sum(result["canceled"]), 1)
        self.assertEqual(result["observations"][4]["level"], 2)
        self.assertEqual(result["observations"][4]["pending"], 0)
        self.assertEqual(result["outputs"], [
            (10, packed_status(high=0)),
            (20, packed_status(high=1, rising=1)),
        ])

    def test_parameterized_widths_are_exact(self):
        for width in (1, 4, 8, 16, 32):
            with self.subTest(width=width):
                mask = (1 << width) - 1
                steps = [
                    {"value": 0, "valid": 1, "ready": 1},
                    {"value": mask, "high": 1, "control": 1, "valid": 1, "ready": 1},
                    {"value": (mask ^ 0b1010) & mask, "high": 0, "valid": 1, "ready": 1},
                ]
                dut = ArithmeticStatusPath(width=width, depth=4)
                result = run_cycles(dut, steps, drain_cycles=6)
                self.assertEqual(
                    [value for value, _ in result["outputs"]],
                    [0, mask, (mask ^ 0b1010) & mask],
                )


    def test_randomized_handshake_cancel_and_status_model(self):
        rng = random.Random(76831)
        width = 8
        depth = 3
        cycles = 240
        dut = ArithmeticStatusPath(width=width, depth=depth)
        actual_outputs = []
        expected_outputs = []

        async def testbench(ctx):
            queue = deque()
            pending = None
            last_high = 0
            mask = (1 << width) - 1

            async def drive_cycle(valid, value, high, control, cancel, output_ready):
                nonlocal pending, last_high

                ctx.set(dut.i_valid, valid)
                ctx.set(dut.i_value, value)
                ctx.set(dut.i_high_change, high)
                ctx.set(dut.i_control_only, control)
                ctx.set(dut.i_cancel, cancel)
                ctx.set(dut.i_ready, output_ready)

                hardware_ready = ctx.get(dut.o_ready)
                hardware_valid = ctx.get(dut.o_valid)

                cancel_now = pending is not None and cancel
                commit_now = (
                    pending is not None
                    and not cancel
                    and len(queue) < depth
                )
                model_ready = pending is None or commit_now or cancel_now
                self.assertEqual(hardware_ready, int(model_ready))

                if hardware_valid and output_ready:
                    actual_outputs.append((
                        ctx.get(dut.o_value),
                        ctx.get(dut.o_status),
                    ))

                output_consumed = bool(queue) and output_ready
                if output_consumed:
                    expected_outputs.append(queue[0])

                await ctx.tick()

                if output_consumed:
                    queue.popleft()
                if commit_now:
                    pending_value, pending_high, pending_control = pending
                    status = packed_status(
                        high=pending_high,
                        rising=int(pending_high and not last_high),
                        falling=int(not pending_high and last_high),
                        control=pending_control,
                    )
                    queue.append((pending_value, status))
                    last_high = pending_high

                accepted = valid and model_ready
                if accepted:
                    pending = (value & mask, high, control)
                elif commit_now or cancel_now:
                    pending = None

            for _ in range(cycles):
                pending_exists = pending is not None
                await drive_cycle(
                    valid=int(rng.random() < 0.78),
                    value=rng.randrange(1 << width),
                    high=rng.randrange(2),
                    control=rng.randrange(2),
                    cancel=int(pending_exists and rng.random() < 0.08),
                    output_ready=int(rng.random() < 0.62),
                )

            for _ in range(depth + 5):
                await drive_cycle(0, 0, 0, 0, 0, 1)

        simulator = Simulator(dut)
        simulator.add_clock(Period(us=1))
        simulator.add_testbench(testbench)
        simulator.run()

        self.assertEqual(actual_outputs, expected_outputs)
        self.assertGreater(len(expected_outputs), 50)


if __name__ == "__main__":
    unittest.main()
