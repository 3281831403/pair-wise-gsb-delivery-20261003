import importlib.util
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from amaranth import ClockDomain, Module, Period
from amaranth.back import verilog
from amaranth.sim import Simulator

from .utils import FHDLTestCase


_EXAMPLE_PATH = (Path(__file__).parent / ".." / "examples" / "basic" / "arbiter.py").resolve()
_spec = importlib.util.spec_from_file_location("arbiter_example", _EXAMPLE_PATH)
arbiter_example = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(arbiter_example)


class HeldArbiterTestCase(FHDLTestCase):
    def _simulate(self, fragment, testbench, clock=True):
        sim = Simulator(fragment)
        if clock:
            sim.add_clock(Period(MHz=1))
        sim.add_testbench(testbench)
        sim.run()

    def test_grant_held_during_stall(self):
        dut = arbiter_example.HeldArbiter(width=8)
        handshakes = []

        async def testbench(ctx):
            ctx.set(dut.i0.valid, 1)
            ctx.set(dut.i0.payload, 0x10)
            ctx.set(dut.i1.valid, 0)
            ctx.set(dut.o.ready, 0)
            await ctx.tick()

            # i0 becomes visible. i1 requests while the downstream is stalled
            # for three cycles; the held item must not change source or data.
            ctx.set(dut.i1.valid, 1)
            ctx.set(dut.i1.payload, 0x21)
            for _ in range(3):
                _, _, grant, valid, ready, payload = await ctx.tick().sample(
                    dut.grant, dut.o.valid, dut.o.ready, dut.o.payload)
                self.assertEqual((grant, valid, ready, payload), (0, 1, 0, 0x10))
                self.assertEqual(ctx.get(dut.i0.ready), 0)
                self.assertEqual(ctx.get(dut.i1.ready), 0)

            # Releasing ready accepts the held item on that edge; i1 only
            # becomes visible afterwards.
            ctx.set(dut.o.ready, 1)
            _, _, grant, valid, ready, payload = await ctx.tick().sample(
                dut.grant, dut.o.valid, dut.o.ready, dut.o.payload)
            self.assertEqual((grant, valid, ready, payload), (0, 1, 1, 0x10))
            handshakes.append((grant, payload))

            _, _, grant, valid, ready, payload = await ctx.tick().sample(
                dut.grant, dut.o.valid, dut.o.ready, dut.o.payload)
            self.assertEqual((grant, valid, ready, payload), (1, 1, 1, 0x21))
            handshakes.append((grant, payload))

        self._simulate(dut, testbench)
        self.assertEqual(handshakes, [(0, 0x10), (1, 0x21)])

    def test_withdrawn_request_no_phantom(self):
        dut = arbiter_example.HeldArbiter(width=8)
        handshakes = []

        async def testbench(ctx):
            ctx.set(dut.i0.valid, 1)
            ctx.set(dut.i0.payload, 0x10)
            ctx.set(dut.o.ready, 0)
            await ctx.tick()
            await ctx.tick()
            _, _, grant, valid, _ready, payload = await ctx.tick().sample(
                dut.grant, dut.o.valid, dut.o.ready, dut.o.payload)
            self.assertEqual((grant, valid, payload), (0, 1, 0x10))

            # The request disappears before any handshake: no beat is accepted.
            ctx.set(dut.i0.valid, 0)
            await ctx.tick()
            _, _, _grant, valid, ready, _payload = await ctx.tick().sample(
                dut.grant, dut.o.valid, dut.o.ready, dut.o.payload)
            self.assertEqual((valid, ready), (0, 0))
            self.assertEqual(ctx.get(dut.i0.ready), 0)
            self.assertEqual(ctx.get(dut.i1.ready), 0)

            # A later request from the other source is delivered normally.
            ctx.set(dut.i1.valid, 1)
            ctx.set(dut.i1.payload, 0x21)
            await ctx.tick()
            _, _, grant, valid, _ready, payload = await ctx.tick().sample(
                dut.grant, dut.o.valid, dut.o.ready, dut.o.payload)
            self.assertEqual((grant, valid, payload), (1, 1, 0x21))
            ctx.set(dut.o.ready, 1)
            _, _, grant, valid, ready, payload = await ctx.tick().sample(
                dut.grant, dut.o.valid, dut.o.ready, dut.o.payload)
            self.assertEqual((grant, valid, ready, payload), (1, 1, 1, 0x21))
            handshakes.append((grant, payload))

        self._simulate(dut, testbench)
        self.assertEqual(handshakes, [(1, 0x21)])

    def test_back_to_back_without_stall(self):
        dut = arbiter_example.HeldArbiter(width=8)
        observed = []

        async def testbench(ctx):
            ctx.set(dut.o.ready, 1)
            ctx.set(dut.i0.valid, 1)
            ctx.set(dut.i1.valid, 1)
            ctx.set(dut.i0.payload, 0x40)
            ctx.set(dut.i1.payload, 0x80)
            await ctx.tick()
            for cycle in range(8):
                ctx.set(dut.i0.payload, 0x40 + cycle)
                ctx.set(dut.i1.payload, 0x80 + cycle)
                _, _, grant, valid, ready, payload = await ctx.tick().sample(
                    dut.grant, dut.o.valid, dut.o.ready, dut.o.payload)
                observed.append((grant, valid, ready, payload))

        self._simulate(dut, testbench)
        expected = []
        for sample in range(8):
            cycle = sample + 1
            if sample % 2 == 0:
                expected.append((1, 1, 1, 0x80 + (cycle - 1)))
            else:
                expected.append((0, 1, 1, 0x40 + (cycle - 1)))
        self.assertEqual(observed, expected)

    def test_service_order_around_stall_release(self):
        dut = arbiter_example.HeldArbiter(width=8)
        handshakes = []

        async def testbench(ctx):
            # Priority source 0 keeps requesting; downstream initially stalls.
            ctx.set(dut.i0.valid, 1)
            ctx.set(dut.i0.payload, 0x10)
            ctx.set(dut.i1.valid, 0)
            ctx.set(dut.o.ready, 0)
            await ctx.tick()

            # Source 1's first item arrives before the stall is released.
            ctx.set(dut.i1.valid, 1)
            ctx.set(dut.i1.payload, 0x21)
            await ctx.tick()
            _, _, grant, valid, ready, payload = await ctx.tick().sample(
                dut.grant, dut.o.valid, dut.o.ready, dut.o.payload)
            self.assertEqual((grant, valid, ready, payload), (0, 1, 0, 0x10))

            ctx.set(dut.o.ready, 1)
            _, _, grant, _v, _r, payload = await ctx.tick().sample(
                dut.grant, dut.o.valid, dut.o.ready, dut.o.payload)
            handshakes.append((grant, payload))
            _, _, grant, _v, _r, payload = await ctx.tick().sample(
                dut.grant, dut.o.valid, dut.o.ready, dut.o.payload)
            handshakes.append((grant, payload))

            # Stall again; source 0's next item is the visible one.
            ctx.set(dut.o.ready, 0)
            ctx.set(dut.i0.payload, 0x11)
            await ctx.tick()
            _, _, grant, valid, ready, payload = await ctx.tick().sample(
                dut.grant, dut.o.valid, dut.o.ready, dut.o.payload)
            self.assertEqual((grant, valid, ready, payload), (0, 1, 0, 0x11))

            # Source 1's second item arrives during this new stall.
            ctx.set(dut.i1.payload, 0x22)
            await ctx.tick()
            _, _, grant, valid, ready, payload = await ctx.tick().sample(
                dut.grant, dut.o.valid, dut.o.ready, dut.o.payload)
            self.assertEqual((grant, valid, ready, payload), (0, 1, 0, 0x11))

            ctx.set(dut.o.ready, 1)
            _, _, grant, _v, _r, payload = await ctx.tick().sample(
                dut.grant, dut.o.valid, dut.o.ready, dut.o.payload)
            handshakes.append((grant, payload))
            _, _, grant, _v, _r, payload = await ctx.tick().sample(
                dut.grant, dut.o.valid, dut.o.ready, dut.o.payload)
            handshakes.append((grant, payload))

        self._simulate(dut, testbench)
        self.assertEqual(handshakes, [(0, 0x10), (1, 0x21), (0, 0x11), (1, 0x22)])

    def test_direct_one_hot_mux(self):
        dut = arbiter_example.OneHotMux(width=8)

        async def testbench(ctx):
            ctx.set(dut.a, 0x5A)
            ctx.set(dut.b, 0xA5)
            ctx.set(dut.select, 0b01)
            await ctx.tick()
            self.assertEqual(ctx.get(dut.o), 0x5A)
            ctx.set(dut.select, 0b10)
            await ctx.tick()
            self.assertEqual(ctx.get(dut.o), 0xA5)
            ctx.set(dut.select, 0b00)
            await ctx.tick()
            self.assertEqual(ctx.get(dut.o), 0)

        m = Module()
        m.domains.sync = ClockDomain()
        m.submodules.dut = dut
        self._simulate(m, testbench)

    def test_synthesis_has_no_latches_and_width_independent_control(self):
        yosys = shutil.which("yosys")
        if yosys is None:
            self.skipTest("yosys is not available")

        def synthesized(width):
            rtl = verilog.convert(arbiter_example.HeldArbiter(width))
            tmp = Path(__file__).parent / f"_synth_arbiter_{width}"
            tmp.mkdir(exist_ok=True)
            (tmp / "top.v").write_text(rtl)
            (tmp / "synth.ys").write_text(
                "read_verilog top.v\nsynth -flatten -top top\nstat\n")
            result = subprocess.run(
                [yosys, "-s", "synth.ys"], cwd=tmp,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            self.assertEqual(result.returncode, 0, result.stdout)
            statistics = result.stdout.split("Printing statistics.")[-1]
            cells = dict(
                (name.lstrip("\\"), int(count))
                for count, name in re.findall(r"^\s+(\d+)\s+(\S+)", statistics, re.M)
                if name.lstrip("\\").startswith("$")
            )
            latch_cells = sum(
                count for name, count in cells.items() if "LATCH" in name)
            flip_flops = sum(
                count for name, count in cells.items() if "DFF" in name)
            return latch_cells, flip_flops, cells

        narrow_latches, narrow_dff, narrow_cells = synthesized(8)
        wide_latches, wide_dff, wide_cells = synthesized(64)

        self.assertEqual(narrow_latches, 0)
        self.assertEqual(wide_latches, 0)
        # The arbiter control is a single 1-bit grant register regardless of
        # payload width; only the combinational data mux scales with width.
        self.assertEqual(narrow_dff, 1)
        self.assertEqual(wide_dff, 1)
        self.assertGreater(narrow_cells[r"$_MUX_"], 0)
        self.assertGreater(wide_cells[r"$_MUX_"], narrow_cells[r"$_MUX_"])


if __name__ == "__main__":
    unittest.main()

