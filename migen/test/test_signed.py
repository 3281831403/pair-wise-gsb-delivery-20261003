import unittest

from migen import *
from migen.fhdl import verilog
from migen.test.support import SimCase


class SignedCase(SimCase, unittest.TestCase):
    class TestBench(Module):
        def __init__(self):
            self.a = Signal((3, True))
            self.b = Signal((4, True))
            comps = [
                lambda p, q: p > q,
                lambda p, q: p >= q,
                lambda p, q: p < q,
                lambda p, q: p <= q,
                lambda p, q: p == q,
                lambda p, q: p != q,
            ]
            self.vals = []
            for asign in 1, -1:
                for bsign in 1, -1:
                    for f in comps:
                        r = Signal()
                        r0 = f(asign*self.a, bsign*self.b)
                        self.comb += r.eq(r0)
                        self.vals.append((asign, bsign, f, r, r0.op))

    def test_comparisons(self):
        def gen():
            for i in range(-4, 4):
                yield self.tb.a.eq(i)
                yield self.tb.b.eq(i)
                a = yield self.tb.a
                b = yield self.tb.b
                for asign, bsign, f, r, op in self.tb.vals:
                    r, r0 = (yield r), f(asign*a, bsign*b)
                    self.assertEqual(r, int(r0),
                            "got {}, want {}*{} {} {}*{} = {}".format(
                                r, asign, a, op, bsign, b, r0))
                yield
        self.run_with(gen())


class SignedSelectionCase(unittest.TestCase):
    def test_selections_are_unsigned(self):
        a = Signal((8, True), name_override="a")
        b = Signal((4, True), name_override="b")
        lt = Signal(name_override="lt")
        ge = Signal(name_override="ge")

        m = Module()
        m.comb += [
            lt.eq(a[:4] < b),
            ge.eq(a.part(0, 4) >= b),
        ]
        src = verilog.convert(m, ios={a, b, lt, ge}, name="top").main_source
        self.assertIn("$signed({1'd0, a[3:0]}) < b", src)
        self.assertIn("$signed({1'd0, a[1'd0+:4]}) >= b", src)

    def test_single_bit_slice_is_unsigned(self):
        a = Signal((1, True), name_override="a")
        b = Signal((1, True), name_override="b")
        lt = Signal(name_override="lt")

        m = Module()
        m.comb += lt.eq(a[:] < b)
        src = verilog.convert(m, ios={a, b, lt}, name="top").main_source
        self.assertIn("$signed({1'd0, a}) < b", src)
