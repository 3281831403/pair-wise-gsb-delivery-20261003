"""Top-level wrapper around :class:`PulseFIFO` for simulation and export.

Creates the two asynchronous clock domains explicitly and drives their reset
through :class:`ResetSynchronizer` instances, so the same elaborated design is
used by the Python simulator, the exported Verilog and the synthesis flow.
"""

from amaranth.hdl import *
from amaranth.lib.cdc import ResetSynchronizer

from .pulse_fifo import PulseFIFO


class PulseSyncTop(Elaboratable):
    def __init__(self, depth, *, simple=False, stages=2,
                 f_domain="fast", s_domain="slow"):
        self.f_domain = f_domain
        self.s_domain = s_domain
        self.rst = Signal()
        self.f_clk = Signal()
        self.s_clk = Signal()

        self.dut = PulseFIFO(
            depth, f_domain=f_domain, s_domain=s_domain,
            simple=simple, stages=stages)

    def elaborate(self, platform):
        m = Module()
        cd_f = ClockDomain(self.f_domain, async_reset=True)
        cd_s = ClockDomain(self.s_domain, async_reset=True)
        cd_f.clk = self.f_clk
        cd_s.clk = self.s_clk
        m.domains += cd_f
        m.domains += cd_s
        m.submodules.dut = self.dut

        m.submodules.rst_f = ResetSynchronizer(
            self.rst, domain=self.f_domain)
        m.submodules.rst_s = ResetSynchronizer(
            self.rst, domain=self.s_domain)

        m.d.comb += self.dut.rst.eq(self.rst)
        return m
