import doctest
import random
import unittest

import pyrtl
from pyrtl.rtllib.barrel import (
    Direction,
    Mode,
    WindowedShifter,
    barrel_shifter,
    windowed_shifter,
)


class TestDocTests(unittest.TestCase):
    """Test documentation examples."""

    def test_doctests(self):
        failures, tests = doctest.testmod(m=pyrtl.rtllib.barrel)
        self.assertGreater(tests, 0)
        self.assertEqual(failures, 0)


class TestBarrel(unittest.TestCase):
    def setUp(self):
        pyrtl.reset_working_block()
        self.inp_val = pyrtl.Input(8, "inp_val")
        self.inp_shift = pyrtl.Input(2, "inp_shift")
        self.out_zeros = pyrtl.Output(18, "out_zeros")
        self.out_ones = pyrtl.Output(18, "out_ones")

    def test_shift_left(self):
        random.seed(777906373)
        self.out_zeros <<= barrel_shifter(
            self.inp_val, bit_in=0, direction=Direction.LEFT, shift_dist=self.inp_shift
        )
        self.out_ones <<= barrel_shifter(
            self.inp_val, bit_in=1, direction=Direction.LEFT, shift_dist=self.inp_shift
        )

        sim = pyrtl.Simulation()
        vals = [random.randint(0, 20) for v in range(20)]
        shifts = [random.randint(0, 3) for s in range(20)]
        for i in range(len(vals)):
            sim.step({self.inp_val: vals[i], self.inp_shift: shifts[i]})
            base_sum = vals[i] * pow(2, shifts[i])
            self.assertEqual(sim.inspect(self.out_zeros), base_sum)
            self.assertEqual(
                sim.inspect(self.out_ones), base_sum + pow(2, shifts[i]) - 1
            )

    def test_shift_right(self):
        random.seed(777906374)
        self.out_zeros <<= barrel_shifter(
            self.inp_val, bit_in=0, direction=Direction.RIGHT, shift_dist=self.inp_shift
        )
        self.out_ones <<= barrel_shifter(
            self.inp_val, bit_in=1, direction=Direction.RIGHT, shift_dist=self.inp_shift
        )

        sim = pyrtl.Simulation()
        vals = [random.randint(0, 20) for v in range(20)]
        shifts = [random.randint(0, 3) for s in range(20)]
        for i in range(len(vals)):
            sim.step({self.inp_val: vals[i], self.inp_shift: shifts[i]})
            base_sum = int(vals[i] / pow(2, shifts[i]))
            self.assertEqual(
                sim.inspect(self.out_zeros), base_sum, f"failed on value {vals[i]}"
            )
            extra_sum = sum(
                [pow(2, len(self.inp_val) - b - 1) for b in range(shifts[i])]
            )
            self.assertEqual(
                sim.inspect(self.out_ones),
                base_sum + extra_sum,
                f"failed on value {vals[i]}",
            )


def _get_bit(value, index):
    return (value >> index) & 1


def _set_bit(value, index, bit, width):
    mask = 1 << index
    if bit:
        return value | mask
    return value & ~mask & ((1 << width) - 1)


def reference_windowed(
    data, start, length, dist, direction, mode, fill, bypass_mask, width
):
    """Independent, obviously-correct python model of the windowed shifter."""
    valid = (
        start + length <= width
        and start < width
        and length <= width
    )
    if not valid:
        return data, False

    result = data
    for position in range(width):
        if start <= position < start + length:
            local = position - start
            if mode == Mode.CIRCULAR:
                if length == 0:
                    continue
                folded = dist % length
                if direction == Direction.LEFT:
                    source_local = (local - folded) % length
                else:
                    source_local = (local + folded) % length
                bit = _get_bit(data, start + source_local)
            else:
                source_local = (
                    local - dist if direction == Direction.LEFT else local + dist
                )
                if 0 <= source_local < length:
                    bit = _get_bit(data, start + source_local)
                else:
                    bit = fill
            result = _set_bit(result, position, bit, width)
        elif _get_bit(bypass_mask, position):
            # An out-of-window bypass update changes only its own position.
            result = _set_bit(result, position, fill, width)
        else:
            result = _set_bit(result, position, _get_bit(data, position), width)
    return result, True


class TestWindowedShifter(unittest.TestCase):
    def _build(self, width, dist_extra_bits=2):
        pyrtl.reset_working_block()
        self.width = width
        self.start_bits = max(1, (width - 1).bit_length())
        self.len_bits = (width + 1).bit_length()
        self.dist_bits = width.bit_length() + dist_extra_bits
        self.data = pyrtl.Input(width, "data")
        self.start = pyrtl.Input(self.start_bits, "start")
        self.length = pyrtl.Input(self.len_bits, "length")
        self.dist = pyrtl.Input(self.dist_bits, "dist")
        self.direction = pyrtl.Input(1, "direction")
        self.mode = pyrtl.Input(1, "mode")
        self.fill = pyrtl.Input(1, "fill")
        self.bypass = pyrtl.Input(width, "bypass")
        shifted, valid = windowed_shifter(
            self.data,
            self.start,
            self.length,
            self.dist,
            self.direction,
            self.mode,
            self.fill,
            self.bypass,
        )
        self.output = pyrtl.Output(width, "output")
        self.valid = pyrtl.Output(1, "valid")
        self.output <<= shifted
        self.valid <<= valid
        self.sim = pyrtl.Simulation()

    def _step(self, data, start, length, dist, direction, mode, fill, bypass):
        self.sim.step({
            "data": data,
            "start": start,
            "length": length,
            "dist": dist,
            "direction": int(direction),
            "mode": int(mode),
            "fill": fill,
            "bypass": bypass,
        })
        return self.sim.inspect("output"), self.sim.inspect("valid")

    def test_matches_reference_randomized(self):
        for width, seed, trials in ((8, 101, 3000), (13, 202, 1500),
                                    (7, 303, 1500), (1, 404, 500)):
            self._build(width)
            random.seed(seed)
            for _ in range(trials):
                data = random.randint(0, (1 << width) - 1)
                start = random.randint(0, width - 1)
                length = random.randint(0, width - start)
                dist = random.randint(0, (1 << self.dist_bits) - 1)
                direction = random.choice(list(Direction))
                mode = random.choice(list(Mode))
                fill = random.randint(0, 1)
                bypass = random.randint(0, (1 << width) - 1)
                got, got_valid = self._step(
                    data, start, length, dist, direction, mode, fill, bypass
                )
                expected, exp_valid = reference_windowed(
                    data, start, length, dist, direction, mode, fill,
                    bypass, width,
                )
                self.assertEqual(bool(got_valid), exp_valid)
                self.assertEqual(got, expected)

    def test_circular_many_turns_never_sticks(self):
        # A 13-bit window rotating by one full turn plus one must equal a single
        # step, regardless of how many whole turns are added.
        width = 13
        self._build(width)
        start, length = 0, width
        data = 0b1011001110001
        for extra_turns in range(5):
            dist = length * extra_turns + 1
            got, valid = self._step(
                data, start, length, dist, Direction.LEFT, Mode.CIRCULAR, 0, 0
            )
            expected, _ = reference_windowed(
                data, start, length, dist, Direction.LEFT, Mode.CIRCULAR,
                0, 0, width,
            )
            self.assertTrue(valid)
            self.assertEqual(got, expected)
        # One full turn returns the original window.
        got, _ = self._step(
            data, start, length, length, Direction.RIGHT, Mode.CIRCULAR, 0, 0
        )
        self.assertEqual(got, data)

    def test_window_in_middle_preserves_outside_bits(self):
        width = 16
        self._build(width)
        data = 0xFFFF
        got, valid = self._step(
            data, 5, 4, 2, Direction.LEFT, Mode.LINEAR, 0, 0
        )
        expected, _ = reference_windowed(
            data, 5, 4, 2, Direction.LEFT, Mode.LINEAR, 0, 0, width
        )
        self.assertTrue(valid)
        self.assertEqual(got, expected)
        # Bits outside [5, 9) are untouched.
        outside = ((1 << width) - 1) & ~(0xF << 5)
        self.assertEqual(got & outside, data & outside)

    def test_linear_overflow_fills_only_window(self):
        width = 8
        self._build(width)
        data = 0b10101010
        got, valid = self._step(
            data, 2, 3, 31, Direction.LEFT, Mode.LINEAR, 1, 0
        )
        # The whole window becomes fill, outside bits keep their old value.
        self.assertTrue(valid)
        self.assertEqual(got & (0b111 << 2), 0b111 << 2)
        self.assertEqual(got & ~(0b111 << 2), data & ~(0b111 << 2))

    def test_empty_window_is_identity(self):
        width = 8
        self._build(width)
        data = 0x5A
        got, valid = self._step(
            data, 3, 0, 7, Direction.LEFT, Mode.CIRCULAR, 1, 0
        )
        self.assertTrue(valid)
        self.assertEqual(got, data)

    def test_single_bit_window(self):
        width = 8
        self._build(width)
        # Circular rotation of a single bit is the identity.
        got, valid = self._step(
            0xFF, 4, 1, 13, Direction.LEFT, Mode.CIRCULAR, 0, 0
        )
        self.assertTrue(valid)
        self.assertEqual(got, 0xFF)
        # Linear shift of a single bit pushes it out, replacing it with fill.
        got, _ = self._step(
            0xFF, 4, 1, 1, Direction.LEFT, Mode.LINEAR, 0, 0
        )
        self.assertEqual(got & (1 << 4), 0)

    def test_illegal_window_reports_invalid(self):
        width = 8
        self._build(width)
        for start, length in ((7, 2), (4, 5), (1, width)):
            _, valid = self._step(
                0, start, length, 1, Direction.LEFT, Mode.LINEAR, 0, 0
            )
            self.assertEqual(valid, 0)

    def test_bypass_only_changes_allowed_positions(self):
        width = 8
        self._build(width)
        data = 0b11110000
        start, length = 0, 4
        # Every bypass bit is set, but in-window bits must still follow the shift.
        got, valid = self._step(
            data, start, length, 0, Direction.LEFT, Mode.LINEAR, 1,
            (1 << width) - 1,
        )
        self.assertTrue(valid)
        # Out-of-window bits take the fill value; in-window bits keep data.
        self.assertEqual(got >> length, (1 << (width - length)) - 1)
        self.assertEqual(got & ((1 << length) - 1), data & ((1 << length) - 1))

    def test_back_to_back_reconfiguration(self):
        # Two very different configs on consecutive cycles must both be correct.
        width = 8
        self._build(width)
        cases = [
            (0x8B, 2, 4, 9, Direction.LEFT, Mode.LINEAR, 1, 0xB2),
            (0xE0, 4, 4, 7, Direction.RIGHT, Mode.CIRCULAR, 1, 0x3D),
            (0x00, 0, 8, 1, Direction.LEFT, Mode.LINEAR, 0, 0),
        ]
        for case in cases:
            got, valid = self._step(*case)
            expected, exp_valid = reference_windowed(*case, width)
            self.assertEqual(bool(valid), exp_valid)
            self.assertEqual(got, expected)

    def test_bad_bypass_width_raises(self):
        pyrtl.reset_working_block()
        data = pyrtl.Input(8, "data")
        with self.assertRaises(pyrtl.PyrtlError):
            windowed_shifter(
                data,
                pyrtl.Const(0),
                pyrtl.Const(2),
                pyrtl.Const(1),
                Direction.LEFT,
                Mode.LINEAR,
                0,
                pyrtl.Const(0, bitwidth=7),
            )


class TestWindowedShifterArea(unittest.TestCase):
    def test_area_scales_near_linearly_with_width(self):
        # The design must not store a full word for every possible window length.
        # Gate count should grow close to linearly in the word width (O(N log N)
        # barrel stages), so doubling N should far less than quadruple the gates.
        net_counts = {}
        for width in (8, 16, 32):
            pyrtl.reset_working_block()
            data = pyrtl.Input(width, "data")
            shifted, _ = windowed_shifter(
                data,
                pyrtl.Input(max(1, (width - 1).bit_length()), "start"),
                pyrtl.Input((width + 1).bit_length(), "length"),
                pyrtl.Input(width.bit_length() + 2, "dist"),
                pyrtl.Input(1, "direction"),
                pyrtl.Input(1, "mode"),
                pyrtl.Input(1, "fill"),
                pyrtl.Input(width, "bypass"),
            )
            output = pyrtl.Output(width, "output")
            output <<= shifted
            net_counts[width] = len(pyrtl.working_block().logic)

        growth_16 = net_counts[16] / net_counts[8]
        growth_32 = net_counts[32] / net_counts[16]
        self.assertLess(growth_16, 2.5)
        self.assertLess(growth_32, 2.5)


class TestWindowedShifterStreaming(unittest.TestCase):
    def test_one_result_per_cycle_latency(self):
        pyrtl.reset_working_block()
        width = 8
        unit = WindowedShifter(
            bitwidth=width,
            start_bitwidth=max(1, (width - 1).bit_length()),
            len_bitwidth=(width + 1).bit_length(),
            dist_bitwidth=width.bit_length() + 2,
        )
        sim = pyrtl.Simulation()
        random.seed(555)
        cases = []
        for _ in range(20):
            start = random.randint(0, width - 1)
            cases.append((
                random.randint(0, (1 << width) - 1),
                start,
                random.randint(0, width - start),
                random.randint(0, 31),
                random.randint(0, 1),
                random.randint(0, 1),
                random.randint(0, 1),
                random.randint(0, (1 << width) - 1),
            ))

        def drive(case):
            data, start, length, dist, direction, mode, fill, bypass = case
            sim.step({
                unit.data.name: data,
                unit.window_start.name: start,
                unit.window_len.name: length,
                unit.shift_dist.name: dist,
                unit.direction.name: direction,
                unit.mode.name: mode,
                unit.fill.name: fill,
                unit.bypass_mask.name: bypass,
            })

        # No stalls: drive a new input every cycle; each prior input appears one
        # cycle later on the registered outputs.
        drive(cases[0])
        for index, case in enumerate(cases[1:], start=1):
            previous = cases[index - 1]
            drive(case)
            expected, exp_valid = reference_windowed(*previous, width)
            self.assertEqual(sim.inspect(unit.result), expected)
            self.assertEqual(sim.inspect(unit.valid), int(exp_valid))


if __name__ == "__main__":
    unittest.main()
