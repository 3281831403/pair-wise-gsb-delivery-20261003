import random
import unittest

from migen.genlib.misc import BitSlip, RelockBitSlip
from migen.sim.core import Simulator


class CycleTester:
    def __init__(self, dut):
        self.dut = dut
        self.sim = Simulator(dut, [])
        self.clock_domain = self.sim.fragment.clock_domains["sys"]
        self.evaluator = self.sim.evaluator
        self.evaluator.execute(self.sim.fragment.comb)
        self.sim._commit_and_comb_propagate()

    def _wait_rising(self):
        while True:
            _, rising, falling = self.sim.time.tick()
            if "sys" in rising:
                return
            for name in falling:
                clock_domain = self.sim.fragment.clock_domains[name]
                self.evaluator.assign(clock_domain.clk, 0)
            self.sim._commit_and_comb_propagate()

    def _wait_falling(self):
        while True:
            _, rising, falling = self.sim.time.tick()
            if "sys" in falling:
                self.evaluator.assign(self.clock_domain.clk, 0)
                self.sim._commit_and_comb_propagate()
                return

    def step(self, drives, read_signals):
        for signal, value in drives.items():
            self.evaluator.assign(signal, value)
        self.sim._commit_and_comb_propagate()

        self._wait_rising()
        self.evaluator.assign(self.clock_domain.clk, 1)
        self.evaluator.execute(self.sim.fragment.sync["sys"])
        self.sim._commit_and_comb_propagate()
        self._wait_falling()

        return {
            name: self.evaluator.eval(signal)
            for name, signal in read_signals.items()
        }

    def close(self):
        self.sim.close()


def align_window(history, shift, width):
    return (history >> shift) & ((1 << width) - 1)


def expected_records(width, data, requests, reset_position=0):
    mask = (1 << width) - 1
    position = reset_position
    first_data = 0
    records = []

    for cycle, word in enumerate(data):
        if cycle == 0:
            history = 0
        elif cycle == 1:
            history = data[0] << width
        else:
            history = (data[cycle - 1] << width) | data[cycle - 2]

        delayed_request = requests[cycle - 2] if cycle >= 2 else (0, 0)
        commit = bool(delayed_request[0])
        output_position = delayed_request[1] if commit else position
        output = align_window(history, output_position, width)
        first = 1 if cycle == 0 or commit else 0

        if first:
            first_data = output
        if commit:
            position = delayed_request[1]

        current_request = requests[cycle]
        previous_request = requests[cycle - 1] if cycle > 0 else (0, 0)
        busy = int(bool(current_request[0]) or bool(previous_request[0]))

        records.append({
            "o": output & mask,
            "position": position,
            "valid": 1,
            "first": first,
            "first_data": first_data & mask,
            "busy": busy,
        })

    return records


def run_relock(width, data, requests, reset_position=0):
    dut = RelockBitSlip(width, reset_position=reset_position)
    tester = CycleTester(dut)
    read_signals = {
        name: getattr(dut, name)
        for name in ("o", "position", "valid", "first",
                     "first_data", "busy")
    }
    records = []
    for cycle, word in enumerate(data):
        request, request_position = requests[cycle]
        records.append(tester.step({
            dut.i: word,
            dut.request: request,
            dut.request_position: request_position,
        }, read_signals))
    tester.close()
    return records


def run_bitslip(width, data, position):
    dut = BitSlip(width)
    tester = CycleTester(dut)
    outputs = []
    for word in data:
        record = tester.step({
            dut.i: word,
            dut.value: position,
        }, {"o": dut.o})
        outputs.append(record["o"])
    tester.close()
    return outputs


class TestRelockBitSlip(unittest.TestCase):
    def test_fixed_position_matches_original_bitslip_cycle_by_cycle(self):
        rng = random.Random(76758)
        for width in (2, 3, 4, 5, 8, 16):
            data = [rng.randrange(1 << width) for _ in range(72)]
            for position in range(width):
                requests = [(0, 0)] * len(data)
                guarded = run_relock(
                    width, data, requests, reset_position=position)
                original = run_bitslip(width, data, position)
                self.assertEqual(
                    [record["o"] for record in guarded],
                    original,
                    msg=f"width={width} position={position}")

    def test_random_request_schedule_matches_pipeline_model(self):
        rng = random.Random(20261210)
        for width in (1, 2, 3, 4, 5, 8, 16):
            for _ in range(12):
                length = rng.randrange(24, 96)
                data = [rng.randrange(1 << width) for _ in range(length)]
                requests = []
                for _ in range(length):
                    if rng.random() < 0.35:
                        requests.append((1, rng.randrange(width)))
                    else:
                        requests.append((0, 0))

                actual = run_relock(width, data, requests)
                expected = expected_records(
                    width, data, requests, reset_position=0)
                self.assertEqual(actual, expected,
                                 msg=f"width={width} schedule={requests}")

    def test_adjacent_requests_each_have_complete_boundary(self):
        width = 8
        data = [
            0x10, 0x20, 0x30, 0x40, 0x50, 0x60, 0x70, 0x80,
            0xA5, 0x5A, 0xA5, 0x5A, 0xC3, 0x3C, 0x0F, 0xF0,
        ]
        requests = [(0, 0)] * len(data)
        requests[8] = (1, 3)
        requests[9] = (1, 6)
        requests[10] = (1, 0)

        records = run_relock(width, data, requests)

        self.assertEqual([record["first"] for record in records[10:13]],
                         [1, 1, 1])
        self.assertEqual(records[10]["position"], 3)
        self.assertEqual(records[11]["position"], 6)
        self.assertEqual(records[12]["position"], 0)

        self.assertEqual(records[10]["o"],
                         align_window((data[9] << 8) | data[8], 3, width))
        self.assertEqual(records[11]["o"],
                         align_window((data[10] << 8) | data[9], 6, width))
        self.assertEqual(records[12]["o"], data[10])
        self.assertEqual(records[12]["first_data"], data[10])

        self.assertEqual(records[10]["first_data"], records[10]["o"])
        self.assertEqual(records[11]["first_data"], records[11]["o"])

    def test_old_position_request_keeps_continuous_zero_stream(self):
        width = 8
        data = [0xA5] * 12
        requests = [(0, 0)] * len(data)
        requests[6] = (1, 0)

        records = run_relock(width, data, requests, reset_position=0)
        boundary = records[8]

        self.assertEqual(boundary["first"], 1)
        self.assertEqual(boundary["position"], 0)
        self.assertEqual(boundary["o"], data[6])
        self.assertEqual(boundary["first_data"], data[6])
        self.assertEqual([record["o"] for record in records[8:]],
                         data[6:10])


if __name__ == "__main__":
    unittest.main()
