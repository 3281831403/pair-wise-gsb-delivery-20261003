import unittest

from migen import *
from migen.genlib.coding import *

from migen.test.support import SimCase


class EncCase(SimCase, unittest.TestCase):
    class TestBench(Module):
        def __init__(self):
            self.submodules.dut = Encoder(8)

    def test_sizes(self):
        self.assertEqual(len(self.tb.dut.i), 8)
        self.assertEqual(len(self.tb.dut.o), 3)
        self.assertEqual(len(self.tb.dut.n), 1)

    def test_run_sequence(self):
        seq = list(range(1<<8))
        def gen():
            for _ in range(256):
                if seq:
                    yield self.tb.dut.i.eq(seq.pop(0))
                if (yield self.tb.dut.n):
                    self.assertNotIn((yield self.tb.dut.i), [1<<i for i in range(8)])
                else:
                    self.assertEqual((yield self.tb.dut.i), 1<<(yield self.tb.dut.o))
                yield
        self.run_with(gen())


class PrioEncCase(SimCase, unittest.TestCase):
    class TestBench(Module):
        def __init__(self):
            self.submodules.dut = PriorityEncoder(8)

    def test_sizes(self):
        self.assertEqual(len(self.tb.dut.i), 8)
        self.assertEqual(len(self.tb.dut.o), 3)
        self.assertEqual(len(self.tb.dut.n), 1)

    def test_run_sequence(self):
        seq = list(range(1<<8))
        def gen():
            for _ in range(256):
                if seq:
                    yield self.tb.dut.i.eq(seq.pop(0))
                i = yield self.tb.dut.i
                if (yield self.tb.dut.n):
                    self.assertEqual(i, 0)
                else:
                    o = yield self.tb.dut.o
                    if o > 0:
                        self.assertEqual(i & 1<<(o - 1), 0)
                    self.assertGreaterEqual(i, 1<<o)
                yield
        self.run_with(gen())


class DecCase(SimCase, unittest.TestCase):
    class TestBench(Module):
        def __init__(self):
            self.submodules.dut = Decoder(8)

    def test_sizes(self):
        self.assertEqual(len(self.tb.dut.i), 3)
        self.assertEqual(len(self.tb.dut.o), 8)
        self.assertEqual(len(self.tb.dut.n), 1)

    def test_run_sequence(self):
        seq = list(range(8*2))
        def gen():
            for _ in range(256):
                if seq:
                    i = seq.pop()
                    yield self.tb.dut.i.eq(i//2)
                    yield self.tb.dut.n.eq(i%2)
                i = yield self.tb.dut.i
                o = yield self.tb.dut.o
                if (yield self.tb.dut.n):
                    self.assertEqual(o, 0)
                else:
                    self.assertEqual(o, 1<<i)
        self.run_with(gen())


class SmallPrioEncCase(SimCase, unittest.TestCase):
    class TestBench(Module):
        def __init__(self):
            self.submodules.dut = PriorityEncoder(1)

    def test_sizes(self):
        self.assertEqual(len(self.tb.dut.i), 1)
        self.assertEqual(len(self.tb.dut.o), 1)
        self.assertEqual(len(self.tb.dut.n), 1)

    def test_run_sequence(self):
        seq = list(range(1))
        def gen():
            for _ in range(5):
                if seq:
                    yield self.tb.dut.i.eq(seq.pop(0))
                i = yield self.tb.dut.i
                if (yield self.tb.dut.n):
                    self.assertEqual(i, 0)
                else:
                    o = yield self.tb.dut.o
                    if o > 0:
                        self.assertEqual(i & 1<<(o - 1), 0)
                    self.assertGreaterEqual(i, 1<<o)
                yield
        self.run_with(gen())


class OneHotSelectorCase(SimCase, unittest.TestCase):
    class TestBench(Module):
        def __init__(self):
            self.submodules.dut = OneHotSelector(4)

    def test_sizes(self):
        self.assertEqual(len(self.tb.dut.i), 4)
        self.assertEqual(len(self.tb.dut.o), 4)
        self.assertEqual(len(self.tb.dut.index), 2)
        self.assertEqual(len(self.tb.dut.none), 1)
        self.assertEqual(len(self.tb.dut.multi), 1)

    def test_legal_classification_and_index(self):
        def gen():
            for lane in range(4):
                yield self.tb.dut.i.eq(1 << lane)
                yield self.tb.dut.ready.eq(1)
                yield
                self.assertEqual((yield self.tb.dut.valid), 1)
                self.assertEqual((yield self.tb.dut.o), 1 << lane)
                self.assertEqual((yield self.tb.dut.index), lane)
                self.assertEqual((yield self.tb.dut.none), 0)
                self.assertEqual((yield self.tb.dut.multi), 0)
                # Match the traditional direct one-hot encoder mapping.
                self.assertEqual((yield self.tb.dut.index), lane)
        self.run_with(gen())

    def test_invalid_classes_and_immediate_recovery(self):
        def gen():
            for bitmap, none, multi in [(0, 1, 0), (0b0101, 0, 1)]:
                yield self.tb.dut.i.eq(bitmap)
                yield self.tb.dut.ready.eq(1)
                yield
                self.assertEqual((yield self.tb.dut.valid), 0)
                self.assertEqual((yield self.tb.dut.o), 0)
                self.assertEqual((yield self.tb.dut.none), none)
                self.assertEqual((yield self.tb.dut.multi), multi)
            # The very next legal input is accepted without an empty beat.
            yield self.tb.dut.i.eq(0b0100)
            yield
            self.assertEqual((yield self.tb.dut.valid), 1)
            self.assertEqual((yield self.tb.dut.o), 0b0100)
            self.assertEqual((yield self.tb.dut.index), 2)
            self.assertEqual((yield self.tb.dut.none), 0)
            self.assertEqual((yield self.tb.dut.multi), 0)
        self.run_with(gen())

    def test_stall_holds_selection_across_invalid(self):
        def gen():
            yield self.tb.dut.i.eq(0b0010)
            yield self.tb.dut.ready.eq(0)
            yield
            self.assertEqual((yield self.tb.dut.valid), 1)
            self.assertEqual((yield self.tb.dut.o), 0b0010)
            self.assertEqual((yield self.tb.dut.index), 1)

            # A later invalid bitmap records a fault, but the established
            # selection remains on the data interface.
            yield self.tb.dut.i.eq(0b1001)
            yield
            self.assertEqual((yield self.tb.dut.valid), 1)
            self.assertEqual((yield self.tb.dut.o), 0b0010)
            self.assertEqual((yield self.tb.dut.index), 1)
            self.assertEqual((yield self.tb.dut.multi), 1)
            yield
            self.assertEqual((yield self.tb.dut.fault), 1)
            self.assertEqual((yield self.tb.dut.fault_multi), 1)

            # A legal zero lane is distinct from the invalid bitmap.
            yield self.tb.dut.i.eq(0b0001)
            yield self.tb.dut.ready.eq(1)
            yield
            self.assertEqual((yield self.tb.dut.valid), 1)
            self.assertEqual((yield self.tb.dut.o), 0b0010)
            yield
            self.assertEqual((yield self.tb.dut.valid), 1)
            self.assertEqual((yield self.tb.dut.o), 0b0001)
            self.assertEqual((yield self.tb.dut.index), 0)
            self.assertEqual((yield self.tb.dut.none), 0)
            yield

            # Clear the independent fault channel while data is valid.
            yield self.tb.dut.fault_ack.eq(1)
            yield
            yield self.tb.dut.fault_ack.eq(0)
            yield
            self.assertEqual((yield self.tb.dut.fault), 0)
            self.assertEqual((yield self.tb.dut.valid), 1)
        self.run_with(gen())

    def test_adjacent_same_lane_samples_are_not_merged(self):
        def gen():
            accepted = 0
            for _ in range(2):
                yield self.tb.dut.i.eq(0b1000)
                yield self.tb.dut.ready.eq(1)
                yield
                self.assertEqual((yield self.tb.dut.valid), 1)
                self.assertEqual((yield self.tb.dut.accept), 1)
                self.assertEqual((yield self.tb.dut.o), 0b1000)
                self.assertEqual((yield self.tb.dut.index), 3)
                accepted += 1
            self.assertEqual(accepted, 2)
        self.run_with(gen())

    def test_two_consumer_acks_do_not_create_spurious_data_beat(self):
        def gen():
            # One consumer sees a multi fault while the data interface is
            # empty; an invalid bitmap must not produce a selection beat.
            yield self.tb.dut.i.eq(0b1010)
            yield self.tb.dut.ready.eq(1)
            yield
            self.assertEqual((yield self.tb.dut.valid), 0)
            self.assertEqual((yield self.tb.dut.o), 0)
            self.assertEqual((yield self.tb.dut.fault), 1)

            # The second, independent consumer acknowledges the same
            # diagnostic without turning the invalid bitmap into data.
            yield self.tb.dut.fault_ack.eq(1)
            yield
            yield self.tb.dut.fault_ack.eq(0)
            yield
            self.assertEqual((yield self.tb.dut.valid), 0)
            self.assertEqual((yield self.tb.dut.o), 0)
            self.assertEqual((yield self.tb.dut.fault), 0)

            # The following legal lane zero is a real selection beat.
            yield self.tb.dut.i.eq(0b0001)
            yield
            self.assertEqual((yield self.tb.dut.valid), 1)
            self.assertEqual((yield self.tb.dut.o), 0b0001)
            self.assertEqual((yield self.tb.dut.index), 0)
        self.run_with(gen())


class OneHotSelectorWideCase(SimCase, unittest.TestCase):
    class TestBench(Module):
        def __init__(self):
            self.submodules.dut = OneHotSelector(8)

    def test_all_legal_lanes(self):
        def gen():
            for lane in range(8):
                yield self.tb.dut.i.eq(1 << lane)
                yield self.tb.dut.ready.eq(1)
                yield
                self.assertEqual((yield self.tb.dut.valid), 1)
                self.assertEqual((yield self.tb.dut.o), 1 << lane)
                self.assertEqual((yield self.tb.dut.index), lane)
                self.assertEqual((yield self.tb.dut.none), 0)
                self.assertEqual((yield self.tb.dut.multi), 0)
        self.run_with(gen())
