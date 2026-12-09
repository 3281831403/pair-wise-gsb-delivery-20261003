import unittest

from migen import *
from migen.genlib.divider import (Divider, MODE_UNSIGNED,
                                  MODE_TRUNC_TOWARD_ZERO,
                                  MODE_NONNEGATIVE_REMAINDER,
                                  STATUS_OK, STATUS_DIVIDE_BY_ZERO,
                                  STATUS_QUOTIENT_OVERFLOW)
from migen.test.support import SimCase


def bits(value, width):
    return value & ((1 << width) - 1)


def reference_divide(dividend, divisor, mode, width):
    mask = (1 << width) - 1
    if mode == MODE_UNSIGNED:
        if divisor == 0:
            return 0, 0, STATUS_DIVIDE_BY_ZERO
        quotient, remainder = divmod(dividend & mask, divisor & mask)
        return quotient, remainder, STATUS_OK

    if divisor == 0:
        return 0, 0, STATUS_DIVIDE_BY_ZERO

    minimum_negative = -(1 << (width - 1))
    if dividend == minimum_negative and divisor == -1:
        return (1 << (width - 1)) & mask, 0, STATUS_QUOTIENT_OVERFLOW

    magnitude_quotient, magnitude_remainder = divmod(abs(dividend),
                                                     abs(divisor))
    if mode == MODE_TRUNC_TOWARD_ZERO:
        quotient = -magnitude_quotient if (
            (dividend < 0) != (divisor < 0) and magnitude_quotient) else \
            magnitude_quotient
        remainder = dividend - quotient * divisor
    else:
        remainder = dividend % abs(divisor)
        quotient = (dividend - remainder) // divisor

    return bits(quotient, width), bits(remainder, width), STATUS_OK


class DivisionCase(SimCase, unittest.TestCase):
    class TestBench(Module):
        def __init__(self):
            self.submodules.dut = Divider(4)

    def test_division(self):
        def gen():
            for dividend in range(16):
                for divisor in range(1, 16):
                    with self.subTest(dividend=dividend, divisor=divisor):
                        yield self.tb.dut.dividend_i.eq(dividend)
                        yield self.tb.dut.divisor_i.eq(divisor)
                        yield self.tb.dut.start_i.eq(1)
                        yield
                        yield self.tb.dut.start_i.eq(0)
                        yield
                        while not (yield self.tb.dut.ready_o):
                            yield
                        self.assertEqual((yield self.tb.dut.quotient_o), dividend//divisor)
                        self.assertEqual((yield self.tb.dut.remainder_o), dividend%divisor)
        self.run_with(gen())


class DividerSemanticsCase(SimCase, unittest.TestCase):
    class TestBench(Module):
        def __init__(self, width=8):
            self.submodules.dut = Divider(width)

    def simulate(self, width, transactions):
        self.tb = self.TestBench(width)
        observations = []

        def gen():
            dut = self.tb.dut
            mask = (1 << width) - 1
            for dividend, divisor, mode in transactions:
                yield dut.mode_i.eq(mode)
                yield dut.dividend_i.eq(dividend & mask)
                yield dut.divisor_i.eq(divisor & mask)
                yield dut.start_i.eq(1)
                yield
                yield dut.start_i.eq(0)
                yield
                while not (yield dut.ready_o):
                    yield
                observations.append({
                    "quotient": (yield dut.quotient_o),
                    "remainder": (yield dut.remainder_o),
                    "status": (yield dut.status_o),
                    "valid": (yield dut.valid_o),
                    "error": (yield dut.error_o),
                    "divide_by_zero": (yield dut.divide_by_zero_o),
                    "overflow": (yield dut.quotient_overflow_o),
                })
                yield

        self.run_with(gen())
        return observations

    def assert_matches_reference(self, width, transactions, observations):
        self.assertEqual(len(transactions), len(observations))
        for index, (transaction, observed) in enumerate(
                zip(transactions, observations)):
            dividend, divisor, mode = transaction
            expected_q, expected_r, expected_status = reference_divide(
                dividend, divisor, mode, width)
            with self.subTest(index=index, dividend=dividend,
                             divisor=divisor, mode=mode):
                self.assertEqual(observed["quotient"], expected_q)
                self.assertEqual(observed["remainder"], expected_r)
                self.assertEqual(observed["status"], expected_status)
                self.assertEqual(observed["valid"], 1)
                self.assertEqual(observed["error"],
                                 int(expected_status != STATUS_OK))
                self.assertEqual(observed["divide_by_zero"],
                                 int(expected_status == STATUS_DIVIDE_BY_ZERO))
                self.assertEqual(observed["overflow"],
                                 int(expected_status == STATUS_QUOTIENT_OVERFLOW))

    def test_width_four_all_conventions_and_pairs(self):
        signed_values = range(-8, 8)
        unsigned_values = range(16)
        for mode, values in (
                (MODE_UNSIGNED, unsigned_values),
                (MODE_TRUNC_TOWARD_ZERO, signed_values),
                (MODE_NONNEGATIVE_REMAINDER, signed_values)):
            transactions = [(dividend, divisor, mode)
                            for dividend in values
                            for divisor in values]
            with self.subTest(mode=mode):
                observations = self.simulate(4, transactions)
                self.assert_matches_reference(4, transactions, observations)

    def test_width_eight_key_vectors(self):
        transactions = [
            (-7, 3, MODE_TRUNC_TOWARD_ZERO),
            (-7, 3, MODE_NONNEGATIVE_REMAINDER),
            (7, -3, MODE_TRUNC_TOWARD_ZERO),
            (7, -3, MODE_NONNEGATIVE_REMAINDER),
            (-7, -3, MODE_TRUNC_TOWARD_ZERO),
            (-7, -3, MODE_NONNEGATIVE_REMAINDER),
            (-128, -1, MODE_TRUNC_TOWARD_ZERO),
            (-128, -1, MODE_NONNEGATIVE_REMAINDER),
            (-128, 1, MODE_TRUNC_TOWARD_ZERO),
            (-128, 1, MODE_NONNEGATIVE_REMAINDER),
            (-128, 0, MODE_TRUNC_TOWARD_ZERO),
            (-7, 0, MODE_NONNEGATIVE_REMAINDER),
            (-7, 0, MODE_UNSIGNED),
            (0, 3, MODE_NONNEGATIVE_REMAINDER),
            (127, -1, MODE_TRUNC_TOWARD_ZERO),
            (127, -1, MODE_NONNEGATIVE_REMAINDER),
            (-128, 127, MODE_NONNEGATIVE_REMAINDER),
            (255, 3, MODE_UNSIGNED),
            (249, 3, MODE_UNSIGNED),
        ]
        observations = self.simulate(8, transactions)
        self.assert_matches_reference(8, transactions, observations)
        first = observations[1]
        self.assertEqual((first["quotient"], first["remainder"]),
                         (0xfd, 0x02))
        trunc = observations[0]
        self.assertEqual((trunc["quotient"], trunc["remainder"]),
                         (0xfe, 0xff))
        overflow = observations[6]
        self.assertEqual((overflow["quotient"], overflow["remainder"],
                          overflow["status"]), (0x80, 0x00,
                                                STATUS_QUOTIENT_OVERFLOW))
        zero = observations[10]
        self.assertEqual((zero["quotient"], zero["remainder"],
                         zero["status"]), (0x00, 0x00,
                                           STATUS_DIVIDE_BY_ZERO))

    def test_width_sixteen_boundaries(self):
        transactions = [
            (-7, 3, MODE_TRUNC_TOWARD_ZERO),
            (-7, 3, MODE_NONNEGATIVE_REMAINDER),
            (-32768, -1, MODE_TRUNC_TOWARD_ZERO),
            (-32768, -1, MODE_NONNEGATIVE_REMAINDER),
            (-32768, 3, MODE_TRUNC_TOWARD_ZERO),
            (-32768, 3, MODE_NONNEGATIVE_REMAINDER),
            (-32768, 0, MODE_NONNEGATIVE_REMAINDER),
            (32767, -1, MODE_TRUNC_TOWARD_ZERO),
            (65535, 3, MODE_UNSIGNED),
        ]
        observations = self.simulate(16, transactions)
        self.assert_matches_reference(16, transactions, observations)

    def test_latched_convention_and_operands_during_busy(self):
        self.tb = self.TestBench(8)
        dut = self.tb.dut
        first = []
        second = []

        def gen():
            yield dut.mode_i.eq(MODE_TRUNC_TOWARD_ZERO)
            yield dut.dividend_i.eq(0xf9)
            yield dut.divisor_i.eq(0x03)
            yield dut.start_i.eq(1)
            yield
            yield dut.start_i.eq(0)
            yield dut.mode_i.eq(MODE_NONNEGATIVE_REMAINDER)
            yield dut.dividend_i.eq(0x00)
            yield dut.divisor_i.eq(0x01)
            yield
            while not (yield dut.ready_o):
                yield
            first_quotient = yield dut.quotient_o
            first_remainder = yield dut.remainder_o
            first_status = yield dut.status_o
            first.append((first_quotient, first_remainder, first_status))
            yield

            yield dut.mode_i.eq(MODE_NONNEGATIVE_REMAINDER)
            yield dut.dividend_i.eq(0xf9)
            yield dut.divisor_i.eq(0x03)
            yield dut.start_i.eq(1)
            yield
            yield dut.start_i.eq(0)
            yield dut.mode_i.eq(MODE_TRUNC_TOWARD_ZERO)
            yield dut.dividend_i.eq(0x00)
            yield dut.divisor_i.eq(0x01)
            yield
            while not (yield dut.ready_o):
                yield
            second_quotient = yield dut.quotient_o
            second_remainder = yield dut.remainder_o
            second_status = yield dut.status_o
            second.append((second_quotient, second_remainder, second_status))

        self.run_with(gen())
        self.assertEqual(first[0], (0xfe, 0xff, STATUS_OK))
        self.assertEqual(second[0], (0xfd, 0x02, STATUS_OK))

    def test_ack_and_new_request_same_cycle_keep_status_ownership(self):
        self.tb = self.TestBench(8)
        dut = self.tb.dut
        transactions = [
            (0xf9, 0x00, MODE_TRUNC_TOWARD_ZERO),
            (0xf9, 0x03, MODE_NONNEGATIVE_REMAINDER),
            (0x80, 0xff, MODE_TRUNC_TOWARD_ZERO),
        ]
        observations = []

        def gen():
            for index, (dividend, divisor, mode) in enumerate(transactions):
                yield dut.mode_i.eq(mode)
                yield dut.dividend_i.eq(dividend)
                yield dut.divisor_i.eq(divisor)
                yield dut.start_i.eq(1)
                yield
                yield dut.start_i.eq(0)
                yield
                while not (yield dut.ready_o):
                    yield
                while not (yield dut.valid_o):
                    yield
                observed_quotient = yield dut.quotient_o
                observed_remainder = yield dut.remainder_o
                observed_status = yield dut.status_o
                observations.append((observed_quotient,
                                     observed_remainder,
                                     observed_status))
                if index + 1 < len(transactions):
                    next_dividend, next_divisor, next_mode = transactions[index + 1]
                    yield dut.ack_i.eq(1)
                    yield dut.start_i.eq(1)
                    yield dut.mode_i.eq(next_mode)
                    yield dut.dividend_i.eq(next_dividend)
                    yield dut.divisor_i.eq(next_divisor)
                    yield
                    yield dut.ack_i.eq(0)
                    yield dut.start_i.eq(0)
                    yield

            yield dut.ack_i.eq(1)
            yield
            yield dut.ack_i.eq(0)
            yield
            acknowledged_valid = yield dut.valid_o
            observations.append(("ack_valid", acknowledged_valid))

        self.run_with(gen())
        self.assertEqual(observations[:3], [
            (0x00, 0x00, STATUS_DIVIDE_BY_ZERO),
            (0xfd, 0x02, STATUS_OK),
            (0x80, 0x00, STATUS_QUOTIENT_OVERFLOW),
        ])
        self.assertEqual(observations[3], ("ack_valid", 0))
