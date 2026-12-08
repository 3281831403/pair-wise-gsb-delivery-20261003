"""Unit tests for pulse_sync.pulse_fifo.PulseFIFO."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from amaranth.hdl import Signal
from amaranth.sim import Simulator, Period

from pulse_sync.harness import PulseSyncTop
from pulse_sync.pulse_fifo import PulseFIFO


class PulseFIFOConfigTestCase(unittest.TestCase):
    def test_bad_depth(self):
        with self.assertRaises(TypeError):
            PulseFIFO(0)
        with self.assertRaises(ValueError):
            PulseFIFO(3)

    def test_fifo_requires_depth_two(self):
        with self.assertRaises(ValueError):
            PulseFIFO(1, simple=False)
        # Depth 1 is legal for the simple toggle synchronizer.
        PulseFIFO(1, simple=True)

    def test_bad_stages(self):
        with self.assertRaises(ValueError):
            PulseFIFO(4, stages=1)


class PulseFIFOHardwareTestCase(unittest.TestCase):
    def run_design(self, depth, simple, events, stall_cycles):
        top = PulseSyncTop(depth, simple=simple)
        dut = top.dut
        admitted = []
        delivered = []
        id_counter = [0]
        drain_done = Signal()

        async def producer(ctx):
            ctx.set(top.rst, 1)
            for _ in range(4):
                await ctx.tick("fast")
            ctx.set(top.rst, 0)
            for _ in range(3):
                await ctx.tick("fast")

            pending = 0
            while pending < events:
                event_id = id_counter[0]
                ctx.set(dut.f_event, 1)
                await ctx.tick("fast")
                if ctx.get(dut.f_ready):
                    admitted.append(event_id)
                    id_counter[0] += 1
                    pending += 1
                ctx.set(dut.f_event, 0)
                if simple:
                    for _ in range(12):
                        await ctx.tick("fast")
            while not ctx.get(drain_done):
                await ctx.tick("fast")

        async def consumer(ctx):
            ctx.set(dut.s_ack, 0)
            for _ in range(6 + stall_cycles):
                await ctx.tick("slow")
            consume_probe = dut._probe["consume_s_bin"]
            mod = 1 << consume_probe.shape().width
            prev = ctx.get(consume_probe)
            ctx.set(dut.s_ack, 1)
            while len(delivered) < events:
                await ctx.tick("slow")
                cur = ctx.get(consume_probe)
                advanced = (cur - prev) % mod
                if advanced and len(delivered) < len(admitted):
                    self.assertLess(len(delivered), len(admitted))
                    delivered.append(admitted[len(delivered)])
                prev = cur
            ctx.set(dut.s_ack, 0)
            ctx.set(drain_done, 1)

        sim = Simulator(top)
        sim.add_clock(Period(ns=7), domain="fast")
        sim.add_clock(Period(ns=11), domain="slow")
        sim.add_testbench(producer)
        sim.add_testbench(consumer)
        sim.run()
        return admitted, delivered

    def test_fifo_order_and_count(self):
        admitted, delivered = self.run_design(4, False, 20, 12)
        self.assertEqual(len(admitted), 20)
        self.assertEqual(delivered, admitted)
        self.assertEqual(len(set(delivered)), len(delivered))

    def test_fifo_backpressure(self):
        # More events than the capacity forces f_ready low at some point.
        top = PulseSyncTop(2)
        dut = top.dut
        saw_not_ready = Signal()

        async def bench(ctx):
            ctx.set(top.rst, 1)
            for _ in range(4):
                await ctx.tick("fast")
            ctx.set(top.rst, 0)
            for _ in range(3):
                await ctx.tick("fast")
            sent = 0
            saw_refusal = False
            while sent < 10 and not saw_refusal:
                ctx.set(dut.f_event, 1)
                await ctx.tick("fast")
                if ctx.get(dut.f_ready):
                    sent += 1
                else:
                    ctx.set(saw_not_ready, 1)
                    saw_refusal = True
            ctx.set(dut.f_event, 0)
            self.assertTrue(ctx.get(saw_not_ready))

        sim = Simulator(top)
        sim.add_clock(Period(ns=7), domain="fast")
        sim.add_clock(Period(ns=11), domain="slow")
        sim.add_testbench(bench)
        sim.run()

    def test_simple_spaced_events(self):
        top = PulseSyncTop(4, simple=True)
        dut = top.dut
        admitted = []
        delivered = []

        async def producer(ctx):
            ctx.set(top.rst, 1)
            for _ in range(4):
                await ctx.tick("fast")
            ctx.set(top.rst, 0)
            for _ in range(4):
                await ctx.tick("fast")
            for event_id in range(8):
                self.assertEqual(ctx.get(dut.f_ready), 1)
                ctx.set(dut.f_event, 1)
                await ctx.tick("fast")
                admitted.append(event_id)
                ctx.set(dut.f_event, 0)
                for _ in range(16):
                    await ctx.tick("fast")

        async def monitor(ctx):
            while True:
                _, _, pulse = await ctx.tick("slow").sample(dut.s_pulse)
                if pulse and len(delivered) < len(admitted):
                    delivered.append(admitted[len(delivered)])

        sim = Simulator(top)
        sim.add_clock(Period(ns=7), domain="fast")
        sim.add_clock(Period(ns=11), domain="slow")
        sim.add_testbench(producer)
        sim.add_testbench(monitor, background=True)
        sim.run()
        self.assertEqual(len(admitted), 8)
        self.assertEqual(delivered, admitted)

    def test_reset_clears_both_domains(self):
        top = PulseSyncTop(4)
        dut = top.dut

        async def bench(ctx):
            ctx.set(top.rst, 1)
            for _ in range(4):
                await ctx.tick("fast")
            ctx.set(top.rst, 0)
            for _ in range(3):
                await ctx.tick("fast")
            for _ in range(6):
                ctx.set(dut.f_event, 1)
                await ctx.tick("fast")
            ctx.set(dut.f_event, 0)
            for _ in range(10):
                await ctx.tick("fast")
            self.assertGreater(ctx.get(dut.f_level), 0)

            ctx.set(top.rst, 1)
            for _ in range(6):
                await ctx.tick("fast")
            ctx.set(top.rst, 0)
            for _ in range(10):
                await ctx.tick("slow")
            self.assertEqual(ctx.get(dut.f_level), 0)
            self.assertEqual(ctx.get(dut.s_level), 0)
            self.assertEqual(ctx.get(dut.s_pulse), 0)

        sim = Simulator(top)
        sim.add_clock(Period(ns=7), domain="fast")
        sim.add_clock(Period(ns=11), domain="slow")
        sim.add_testbench(bench)
        sim.run()


if __name__ == "__main__":
    unittest.main()
