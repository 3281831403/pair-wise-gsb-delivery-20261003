import unittest

from migen import *
from migen.genlib.divider import Divider
from migen.test.support import SimCase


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
                        self.assertEqual((yield self.tb.dut.error_o), 0)
                        yield self.tb.dut.ack_i.eq(1)
                        yield
                        yield self.tb.dut.ack_i.eq(0)
        self.run_with(gen())

    def test_divide_by_zero(self):
        def gen():
            yield self.tb.dut.dividend_i.eq(9)
            yield self.tb.dut.divisor_i.eq(0)
            yield self.tb.dut.start_i.eq(1)
            yield
            yield self.tb.dut.start_i.eq(0)
            yield
            while not (yield self.tb.dut.valid_o):
                yield
            self.assertEqual((yield self.tb.dut.error_o), 1)
            self.assertEqual((yield self.tb.dut.quotient_o), 0b1111)
            self.assertEqual((yield self.tb.dut.remainder_o), 9)
            yield self.tb.dut.ack_i.eq(1)
            yield
            yield self.tb.dut.ack_i.eq(0)
        self.run_with(gen())

    def test_overlap_attributes_results(self):
        # A maximum-length division is still busy when a divide by zero
        # is queued behind it; each result keeps its own remainder and
        # error flag.
        def gen():
            yield self.tb.dut.dividend_i.eq(15)
            yield self.tb.dut.divisor_i.eq(2)
            yield self.tb.dut.start_i.eq(1)
            yield
            yield self.tb.dut.start_i.eq(0)
            yield self.tb.dut.dividend_i.eq(6)
            yield self.tb.dut.divisor_i.eq(0)
            yield self.tb.dut.start_i.eq(1)
            self.assertEqual((yield self.tb.dut.accept_o), 1)
            yield
            yield self.tb.dut.start_i.eq(0)
            while not (yield self.tb.dut.valid_o):
                yield
            self.assertEqual((yield self.tb.dut.quotient_o), 7)
            self.assertEqual((yield self.tb.dut.remainder_o), 1)
            self.assertEqual((yield self.tb.dut.error_o), 0)
            yield self.tb.dut.ack_i.eq(1)
            yield
            yield self.tb.dut.ack_i.eq(0)
            yield
            while not (yield self.tb.dut.valid_o):
                yield
            self.assertEqual((yield self.tb.dut.error_o), 1)
            self.assertEqual((yield self.tb.dut.quotient_o), 0b1111)
            self.assertEqual((yield self.tb.dut.remainder_o), 6)
            yield self.tb.dut.ack_i.eq(1)
            yield
            yield self.tb.dut.ack_i.eq(0)
        self.run_with(gen())

    def test_result_held_until_ack(self):
        # While the reader stalls, the complete result and its attribution
        # stay put and do not follow the inputs.
        def gen():
            yield self.tb.dut.dividend_i.eq(13)
            yield self.tb.dut.divisor_i.eq(5)
            yield self.tb.dut.start_i.eq(1)
            yield
            yield self.tb.dut.start_i.eq(0)
            yield
            while not (yield self.tb.dut.valid_o):
                yield
            for _ in range(3):
                yield self.tb.dut.dividend_i.eq(7)
                yield self.tb.dut.divisor_i.eq(1)
                yield
                self.assertEqual((yield self.tb.dut.valid_o), 1)
                self.assertEqual((yield self.tb.dut.quotient_o), 2)
                self.assertEqual((yield self.tb.dut.remainder_o), 3)
                self.assertEqual((yield self.tb.dut.error_o), 0)
            yield self.tb.dut.ack_i.eq(1)
            yield
            yield self.tb.dut.ack_i.eq(0)
            yield
            self.assertEqual((yield self.tb.dut.valid_o), 0)
        self.run_with(gen())

    def test_early_completion(self):
        # Results known without iterating are observably faster, and a full
        # division keeps the original iteration bound.
        def gen():
            yield self.tb.dut.dividend_i.eq(15)
            yield self.tb.dut.divisor_i.eq(2)
            yield self.tb.dut.start_i.eq(1)
            yield
            yield self.tb.dut.start_i.eq(0)
            full = 0
            while not (yield self.tb.dut.valid_o):
                full += 1
                yield
            self.assertEqual(full, 5)
            yield self.tb.dut.ack_i.eq(1)
            yield
            yield self.tb.dut.ack_i.eq(0)
            yield
            yield self.tb.dut.dividend_i.eq(3)
            yield self.tb.dut.divisor_i.eq(15)
            yield self.tb.dut.start_i.eq(1)
            yield
            yield self.tb.dut.start_i.eq(0)
            early = 0
            while not (yield self.tb.dut.valid_o):
                early += 1
                yield
            self.assertEqual((yield self.tb.dut.quotient_o), 0)
            self.assertEqual((yield self.tb.dut.remainder_o), 3)
            self.assertLess(early, full)
            yield self.tb.dut.ack_i.eq(1)
            yield
            yield self.tb.dut.ack_i.eq(0)
        self.run_with(gen())

    def test_independent_results(self):
        # Two requests with identical outcomes are established
        # independently; acknowledging the first does not alter the second.
        def gen():
            yield self.tb.dut.dividend_i.eq(7)
            yield self.tb.dut.divisor_i.eq(2)
            yield self.tb.dut.start_i.eq(1)
            yield
            yield self.tb.dut.start_i.eq(0)
            yield self.tb.dut.dividend_i.eq(10)
            yield self.tb.dut.divisor_i.eq(3)
            yield self.tb.dut.start_i.eq(1)
            yield
            yield self.tb.dut.start_i.eq(0)
            while not (yield self.tb.dut.valid_o):
                yield
            self.assertEqual((yield self.tb.dut.quotient_o), 3)
            self.assertEqual((yield self.tb.dut.remainder_o), 1)
            yield self.tb.dut.ack_i.eq(1)
            yield
            yield self.tb.dut.ack_i.eq(0)
            yield
            while not (yield self.tb.dut.valid_o):
                yield
            self.assertEqual((yield self.tb.dut.quotient_o), 3)
            self.assertEqual((yield self.tb.dut.remainder_o), 1)
            self.assertEqual((yield self.tb.dut.error_o), 0)
            yield self.tb.dut.ack_i.eq(1)
            yield
            yield self.tb.dut.ack_i.eq(0)
        self.run_with(gen())

    def test_continuous_requests(self):
        # Every cycle that accepts a request is used; queued and incoming
        # requests all complete in order.
        def gen():
            requests = [(15, 2), (6, 0), (9, 4)]
            expected = [(7, 1, 0), (0b1111, 6, 1), (2, 1, 0)]
            for dividend, divisor in requests:
                yield self.tb.dut.dividend_i.eq(dividend)
                yield self.tb.dut.divisor_i.eq(divisor)
                yield self.tb.dut.start_i.eq(1)
                yield
                while not (yield self.tb.dut.accept_o):
                    yield
                yield self.tb.dut.start_i.eq(0)
            for quotient, remainder, error in expected:
                while not (yield self.tb.dut.valid_o):
                    yield
                self.assertEqual((yield self.tb.dut.quotient_o), quotient)
                self.assertEqual((yield self.tb.dut.remainder_o), remainder)
                self.assertEqual((yield self.tb.dut.error_o), error)
                yield self.tb.dut.ack_i.eq(1)
                yield
                yield self.tb.dut.ack_i.eq(0)
                yield
        self.run_with(gen())
