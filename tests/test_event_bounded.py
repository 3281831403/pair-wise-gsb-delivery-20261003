# amaranth: UnusedElaboratable=no

import unittest
from amaranth import *
from amaranth.sim import *

from amaranth_soc import event


def _fresh_map(source):
    event_map = event.EventMap()
    event_map.add(source)
    return event_map


def build_dut(count_edges=False, count_width=2):
    """Two edge sources (rise) plus one level source, in that event-map order."""
    edge_0 = event.Source(trigger="rise",  path=("edge_0",))
    edge_1 = event.Source(trigger="rise",  path=("edge_1",))
    level  = event.Source(trigger="level", path=("level",))
    event_map = event.EventMap()
    event_map.add(edge_0)
    event_map.add(edge_1)
    event_map.add(level)
    counted = (edge_0, edge_1) if count_edges else ()
    dut = event.BoundedMonitor(event_map, counted=counted, count_width=count_width)
    return dut, edge_0, edge_1, level


async def pulse(ctx, line):
    ctx.set(line, 1)
    await ctx.tick()
    ctx.set(line, 0)
    await ctx.tick()


async def bus_read(ctx, dut, addr):
    ctx.set(dut.addr, addr)
    ctx.set(dut.r_stb, 1)
    await ctx.tick()
    value = ctx.get(dut.r_data)
    ctx.set(dut.r_stb, 0)
    return value


async def bus_write(ctx, dut, addr, data):
    ctx.set(dut.addr, addr)
    ctx.set(dut.w_data, data)
    ctx.set(dut.w_stb, 1)
    await ctx.tick()
    ctx.set(dut.w_stb, 0)


class BoundedMonitorTestCase(unittest.TestCase):
    def test_construction(self):
        dut, edge_0, edge_1, level = build_dut(count_edges=True, count_width=2)
        self.assertEqual(dut.capacity, 3)
        self.assertEqual(len(dut.enable), 3)
        self.assertEqual(len(dut.pending), 3)
        self.assertEqual(len(dut.saturated), 3)
        self.assertEqual(len(dut.addr), 2)
        self.assertEqual(len(dut.r_data), 3)
        self.assertEqual(len(dut.w_data), 3)

    def test_construction_wrong(self):
        with self.assertRaisesRegex(TypeError,
                r"Event map must be an instance of EventMap"):
            event.BoundedMonitor(event_map="foo")
        with self.assertRaisesRegex(ValueError,
                r"Count width must be a positive integer"):
            event.BoundedMonitor(event.EventMap(), count_width=0)
        _, edge_0, edge_1, level = build_dut()
        with self.assertRaisesRegex(ValueError,
                r"Level-triggered sources cannot be counted"):
            event.BoundedMonitor(_fresh_map(level), counted=(level,))
        other = event.Source(trigger="rise")
        with self.assertRaisesRegex(ValueError,
                r"Counted source must be part of the event map"):
            event.BoundedMonitor(event.EventMap(), counted=(other,))

    def test_backlog_and_same_cycle_ack(self):
        """Observe the existing backlog, then ack part of it while a new edge arrives."""
        dut, edge_0, edge_1, level = build_dut(count_edges=True, count_width=2)

        async def testbench(ctx):
            ctx.set(dut.enable, 0b111)
            await ctx.tick()
            self.assertEqual(ctx.get(dut.src.i), 0)

            # Build a backlog of three accepted events on edge_0.
            for _ in range(3):
                await pulse(ctx, edge_0.i)
            self.assertEqual(ctx.get(dut._count_regs[0]), 3)
            self.assertEqual(ctx.get(dut.pending), 0b001)
            self.assertEqual(ctx.get(dut.saturated), 0b000)
            self.assertEqual(ctx.get(dut.src.i), 1)

            # Software first observes the backlog in a dedicated read bus cycle.
            self.assertEqual(await bus_read(ctx, dut, 0), 0b011)  # count = 3, sat = 0

            # Acknowledge two of them on the same cycle that edge_0 pulses again.
            ctx.set(edge_0.i, 1)
            await bus_write(ctx, dut, 0, 2)
            ctx.set(edge_0.i, 0)
            # 3 accepted-before - 2 acked + 1 accepted-on-the-edge = 2, and not saturated.
            self.assertEqual(ctx.get(dut._count_regs[0]), 2)
            self.assertEqual(ctx.get(dut._sat_regs[0]), 0)
            self.assertEqual(await bus_read(ctx, dut, 0), 0b010)

            # The other edge source stays at its own position; one event lands there now.
            await pulse(ctx, edge_1.i)
            self.assertEqual(ctx.get(dut._count_regs[1]), 1)
            self.assertEqual(await bus_read(ctx, dut, 1), 0b001)

            # Acknowledging more than present clamps to the recorded amount and drains to zero.
            await bus_write(ctx, dut, 0, 3)
            self.assertEqual(ctx.get(dut._count_regs[0]), 0)
            self.assertEqual(ctx.get(dut.pending), 0b010)

            # Level source keeps its ordinary meaning.
            ctx.set(level.i, 1)
            await ctx.tick()
            self.assertEqual(await bus_read(ctx, dut, 2), 0b100)  # pending bit at bit 2
            await bus_write(ctx, dut, 2, 1)
            self.assertEqual(ctx.get(dut.pending), 0b110)  # still high => stays pending
            ctx.set(level.i, 0)
            await bus_write(ctx, dut, 2, 1)
            self.assertEqual(ctx.get(dut.pending), 0b010)

        sim = Simulator(dut)
        sim.add_clock(1e-6)
        sim.add_testbench(testbench)
        with sim.write_vcd(vcd_file="test_event_bounded_backlog.vcd"):
            sim.run()

    def test_saturation_distinguishable(self):
        """Events beyond capacity raise a sticky flag, distinct from an ordinary full count."""
        dut, edge_0, edge_1, level = build_dut(count_edges=True, count_width=2)

        async def testbench(ctx):
            # Mask everything: recording must continue while the output stays quiet.
            ctx.set(dut.enable, 0b000)

            # Exceed the capacity of 3 on edge_0 while masked: 5 pulses, 2 lost.
            for _ in range(5):
                await pulse(ctx, edge_0.i)
            self.assertEqual(ctx.get(dut._count_regs[0]), 3)
            self.assertEqual(ctx.get(dut._sat_regs[0]), 1)
            self.assertEqual(ctx.get(dut.src.i), 0)  # masked output, state retained

            # Saturated source: count = 3 and sat = 1.
            self.assertEqual(await bus_read(ctx, dut, 0), 0b111)

            # Before unmasking, the other edge source triggers and merely fills to capacity,
            # which must look different: count = 3 but sat = 0.
            for _ in range(3):
                await pulse(ctx, edge_1.i)
            self.assertEqual(ctx.get(dut._count_regs[1]), 3)
            self.assertEqual(ctx.get(dut._sat_regs[1]), 0)
            self.assertEqual(await bus_read(ctx, dut, 1), 0b011)

            # Unmask: both report pending, the saturated conclusion is not erased.
            ctx.set(dut.enable, 0b111)
            await ctx.tick()
            self.assertEqual(ctx.get(dut.src.i), 1)
            self.assertEqual(ctx.get(dut.saturated), 0b001)

            # Partially draining the saturated source keeps the sticky flag.
            await bus_write(ctx, dut, 0, 1)
            self.assertEqual(ctx.get(dut._count_regs[0]), 2)
            self.assertEqual(ctx.get(dut._sat_regs[0]), 1)

            # Full drain clears the overflow flag; the source is then ordinary empty.
            await bus_write(ctx, dut, 0, 3)
            self.assertEqual(ctx.get(dut._count_regs[0]), 0)
            self.assertEqual(ctx.get(dut._sat_regs[0]), 0)
            self.assertEqual(ctx.get(dut.saturated), 0b000)

        sim = Simulator(dut)
        sim.add_clock(1e-6)
        sim.add_testbench(testbench)
        with sim.write_vcd(vcd_file="test_event_bounded_saturation.vcd"):
            sim.run()

    def test_mask_gates_output_only(self):
        """Temporarily disabling the output never erases an acknowledged conclusion."""
        dut, edge_0, edge_1, level = build_dut(count_edges=True, count_width=2)

        async def testbench(ctx):
            ctx.set(dut.enable, 0b001)
            await pulse(ctx, edge_0.i)
            self.assertEqual(ctx.get(dut.src.i), 1)

            # Mask the source: output drops, recorded count remains.
            ctx.set(dut.enable, 0b000)
            await ctx.tick()
            self.assertEqual(ctx.get(dut.src.i), 0)
            self.assertEqual(ctx.get(dut._count_regs[0]), 1)

            # An edge accepted while masked still increments the bounded count.
            await pulse(ctx, edge_0.i)
            self.assertEqual(ctx.get(dut._count_regs[0]), 2)

            # Re-enable and acknowledge; the count honestly reflects accepted/acked events.
            ctx.set(dut.enable, 0b001)
            await ctx.tick()
            self.assertEqual(ctx.get(dut.src.i), 1)
            await bus_write(ctx, dut, 0, 2)
            self.assertEqual(ctx.get(dut._count_regs[0]), 0)
            self.assertEqual(ctx.get(dut.src.i), 0)

        sim = Simulator(dut)
        sim.add_clock(1e-6)
        sim.add_testbench(testbench)
        with sim.write_vcd(vcd_file="test_event_bounded_mask.vcd"):
            sim.run()

    def test_read_write_separate_cycles(self):
        """A read and a write are distinct valid bus cycles; the other source keeps moving."""
        dut, edge_0, edge_1, level = build_dut(count_edges=True, count_width=2)

        async def testbench(ctx):
            ctx.set(dut.enable, 0b111)
            await pulse(ctx, edge_0.i)
            await pulse(ctx, edge_0.i)

            # Read cycle: r_stb only, no state change.
            self.assertEqual(await bus_read(ctx, dut, 0), 0b010)
            self.assertEqual(ctx.get(dut._count_regs[0]), 2)

            # While edge_0 is acknowledged, an event on edge_1 must land at its own position.
            ctx.set(edge_1.i, 1)
            await bus_write(ctx, dut, 0, 2)
            ctx.set(edge_1.i, 0)
            self.assertEqual(ctx.get(dut._count_regs[0]), 0)
            self.assertEqual(ctx.get(dut._count_regs[1]), 1)
            self.assertEqual(await bus_read(ctx, dut, 0), 0b000)
            self.assertEqual(await bus_read(ctx, dut, 1), 0b001)

            # Deasserted strobes drive no read data and perform no acknowledgment.
            ctx.set(dut.r_stb, 0)
            ctx.set(dut.w_stb, 0)
            await ctx.tick()
            self.assertEqual(ctx.get(dut._count_regs[1]), 1)

        sim = Simulator(dut)
        sim.add_clock(1e-6)
        sim.add_testbench(testbench)
        with sim.write_vcd(vcd_file="test_event_bounded_bus.vcd"):
            sim.run()

    def test_flag_mode_matches_monitor(self):
        """Default flag mode is the original single-bit behavior and adds no latency."""
        def make(kind):
            src = event.Source(trigger="rise", path=("edge_a",))
            event_map = event.EventMap()
            event_map.add(src)
            dut = event.Monitor(event_map) if kind == "legacy" else event.BoundedMonitor(event_map)
            return dut, src

        legacy, legacy_src = make("legacy")
        bounded, bounded_src = make("bounded")

        async def legacy_bench(ctx):
            ctx.set(legacy.enable, 0b1)
            ctx.set(legacy_src.i, 1)
            await ctx.tick()
            self.assertEqual(ctx.get(legacy.pending), 0b1)
            self.assertEqual(ctx.get(legacy.src.i), 1)
            ctx.set(legacy_src.i, 0)
            await ctx.tick()
            # Same-cycle clear + new edge is retained.
            ctx.set(legacy_src.i, 1)
            ctx.set(legacy.clear, 0b1)
            await ctx.tick()
            ctx.set(legacy_src.i, 0)
            ctx.set(legacy.clear, 0b0)
            self.assertEqual(ctx.get(legacy.pending[0]), 1)

        async def bounded_bench(ctx):
            ctx.set(bounded.enable, 0b1)
            ctx.set(bounded_src.i, 1)
            await ctx.tick()
            self.assertEqual(ctx.get(bounded.pending), 0b1)
            self.assertEqual(ctx.get(bounded.src.i), 1)
            ctx.set(bounded_src.i, 0)
            await ctx.tick()
            # Same-cycle clear + new edge is retained, with no extra latency.
            ctx.set(bounded_src.i, 1)
            ctx.set(bounded.w_stb, 1)
            ctx.set(bounded.w_data, 1)
            ctx.set(bounded.addr, 0)
            await ctx.tick()
            ctx.set(bounded_src.i, 0)
            ctx.set(bounded.w_stb, 0)
            self.assertEqual(ctx.get(bounded._flag_regs[0]), 1)

        def run(dut, bench):
            sim = Simulator(dut)
            sim.add_clock(1e-6)
            sim.add_testbench(bench)
            sim.run()

        run(legacy, legacy_bench)
        run(bounded, bounded_bench)

if __name__ == "__main__":
    unittest.main()
