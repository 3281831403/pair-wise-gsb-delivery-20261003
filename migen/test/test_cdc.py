import unittest

from migen import *
from migen.genlib.cdc import GrayCounter


def to_gray(value, width):
    return (value ^ (value >> 1)) & ((1 << width) - 1)


class TestGrayCounter(unittest.TestCase):
    def _run(self, width, drives):
        """Drive inputs one cycle ahead, then sample each active boundary.

        After an initial setup cycle, every sampled row sees the position,
        Gray code, combinational next-state prediction and acceptance strobes
        for the inputs that are active in that same cycle. The clock edge at
        the end of a cycle moves the position to the sampled prediction.
        """
        dut = GrayCounter(width)
        rows = []

        def tb():
            first = True
            for ce, direction, reposition, value in drives:
                yield dut.ce.eq(ce)
                yield dut.direction.eq(direction)
                yield dut.reposition.eq(reposition)
                yield dut.reposition_value.eq(value)
                yield
                if not first:
                    rows.append((yield from self._sample(dut)))
                first = False

        run_simulation(dut, tb())
        return dut, rows

    @staticmethod
    def _sample(dut):
        return (
            (yield dut.q_binary),
            (yield dut.q),
            (yield dut.q_next_binary),
            (yield dut.q_next),
            (yield dut.accepted),
            (yield dut.step_accepted),
            (yield dut.reposition_accepted),
        )

    def _assert_views_consistent(self, width, row):
        binary, gray, next_binary, next_gray = row[:4]
        self.assertEqual(gray, to_gray(binary, width))
        self.assertEqual(next_gray, to_gray(next_binary, width))

    def test_reset_state(self):
        for width in (4, 12):
            dut = GrayCounter(width)
            row = {}

            def tb():
                yield
                row["value"] = (yield from self._sample(dut))

            run_simulation(dut, tb())
            self.assertEqual(len(dut.q), width)
            self.assertEqual(row["value"][:4], (0, 0, 0, 0))
            self.assertEqual(row["value"][4:], (0, 0, 0))

    def test_forward_full_turn(self):
        width = 4
        mask = (1 << width) - 1
        # One setup cycle (not sampled), then visit every position once.
        drives = [(1, 1, 0, 0)] * (1 << width)
        _, rows = self._run(width, drives)
        self.assertEqual(len(rows), (1 << width) - 1)
        previous_gray = to_gray(0, width)
        for cycle, row in enumerate(rows):
            self._assert_views_consistent(width, row)
            binary, gray, next_binary = row[0], row[1], row[2]
            expected_binary = (cycle + 1) & mask
            self.assertEqual(binary, expected_binary)
            self.assertEqual(next_binary, (expected_binary + 1) & mask)
            self.assertEqual(row[4:], (1, 1, 0))
            self.assertEqual((gray ^ previous_gray).bit_count(), 1)
            previous_gray = gray
        # The turn visits every word and ends one step before wrapping.
        self.assertEqual(previous_gray, to_gray(mask, width))

    def test_forward_wrap_closes_with_one_bit_change(self):
        width = 4
        drives = [(1, 1, 0, 0)] * ((1 << width) + 1)
        _, rows = self._run(width, drives)
        # Sampled positions run 1..15 then wrap to 0 on the final accepted edge.
        self.assertEqual([row[0] for row in rows][-2:], [15, 0])
        self.assertEqual((rows[-2][1] ^ rows[-1][1]).bit_count(), 1)
        self.assertEqual(rows[-1][1], to_gray(0, width))

    def test_backward_full_turn_across_seam(self):
        width = 4
        mask = (1 << width) - 1
        drives = [(1, 0, 0, 0)] * (1 << width)
        _, rows = self._run(width, drives)
        self.assertEqual(len(rows), (1 << width) - 1)
        previous_gray = 0
        for cycle, row in enumerate(rows):
            self._assert_views_consistent(width, row)
            binary = row[0]
            expected_binary = mask - cycle
            self.assertEqual(binary, expected_binary)
            self.assertEqual(row[2], (binary - 1) & mask)
            self.assertEqual(row[4:], (1, 1, 0))
            self.assertEqual((row[1] ^ previous_gray).bit_count(), 1)
            previous_gray = row[1]
        # The first sampled position already crossed the modular 0 -> 15 seam.
        self.assertEqual(rows[0][0], mask)
        self.assertEqual(rows[-1][0], 1)

    def test_direction_change_while_held_keeps_position(self):
        width = 4
        drives = [
            (1, 1, 0, 0),  # setup: 0 -> 1
            (0, 0, 0, 0),  # sampled: hold at 1, direction reversed
            (0, 0, 0, 0),  # sampled: remain held at 1
            (1, 0, 0, 0),  # sampled: reverse step 1 -> 0
            (0, 1, 0, 0),  # sampled: hold at 0, direction forward
            (1, 1, 0, 0),  # sampled: forward step 0 -> 1
        ]
        _, rows = self._run(width, drives)
        self.assertEqual([row[0] for row in rows], [1, 1, 1, 0, 0])
        held = (0, 1, 3)
        for cycle, row in enumerate(rows):
            self._assert_views_consistent(width, row)
            if cycle in held:
                self.assertEqual(row[4:], (0, 0, 0))
                self.assertEqual(row[2], row[0])
        self.assertEqual(rows[0][2], 1)
        self.assertEqual(rows[1][2], 1)
        self.assertEqual(rows[3][2], 0)

    def test_reposition_is_distinct_from_step(self):
        width = 12
        drives = [
            (1, 1, 0, 0),       # setup: normal step 0 -> 1
            (1, 1, 1, 1234),   # sampled: relocation overrides step
            (0, 1, 0, 0),       # sampled: hold at relocated 1234
            (0, 1, 0, 0),       # extra cycle to sample the held state
        ]
        _, rows = self._run(width, drives)
        self.assertEqual([row[0] for row in rows], [1, 1234, 1234])
        self._assert_views_consistent(width, rows[0])
        self.assertEqual(rows[0][2], 1234)
        self.assertEqual(rows[0][4:], (1, 0, 1))
        self._assert_views_consistent(width, rows[1])
        self.assertEqual(rows[1][4:], (0, 0, 0))
        self._assert_views_consistent(width, rows[2])
        self.assertEqual(rows[2][4:], (0, 0, 0))

    def test_prediction_available_at_same_sampling_boundary(self):
        width = 12
        drives = [
            (1, 1, 0, 0),   # setup: 0 -> 1
            (1, 0, 0, 0),   # sampled at 1: predicts 0, edge reverses
            (0, 0, 1, 77),  # sampled at 0: held, predicts relocation 77
            (0, 1, 0, 0),   # sampled at 77: held, no pending movement
            (1, 1, 0, 0),   # sampled at 77: predicts 78, edge advances
        ]
        _, rows = self._run(width, drives)
        self.assertEqual([row[0] for row in rows], [1, 0, 77, 77])
        self.assertEqual([row[2] for row in rows], [0, 77, 77, 78])
        self.assertEqual(rows[1][4:], (1, 0, 1))
        for row in rows:
            self._assert_views_consistent(width, row)


if __name__ == "__main__":
    unittest.main()
