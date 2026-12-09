# amaranth: UnusedElaboratable=no

import unittest

from amaranth.hdl import *
from amaranth.sim import *
from amaranth.lib.dither import Dither

from .utils import FHDLTestCase


def dither_model(samples, width):
    """First-order sigma-delta model accepting one item per valid cycle."""
    accumulator = 0
    mask = 2**width - 1
    output = []
    for value in samples:
        total = accumulator + value
        output.append((total >> width) & 1)
        accumulator = total & mask
    return output


class DitherTestCase(FHDLTestCase):
    def simulate(self, width, samples):
        dut = Dither(width=width)
        sim = Simulator(dut)
        sim.add_clock(Period(MHz=1))

        outputs = []
        async def testbench(ctx):
            for value in samples:
                ctx.set(dut.data, value)
                ctx.set(dut.valid, 1)
                await ctx.tick()
                outputs.append(ctx.get(dut.output))
                self.assertEqual(ctx.get(dut.output_valid), 1)
        sim.add_testbench(testbench)
        sim.run()
        return outputs

    def test_zero_and_full_scale(self):
        self.assertEqual(self.simulate(8, [0] * 256), [0] * 256)
        full = self.simulate(8, [255] * 256)
        self.assertEqual(sum(full), 255)

    def test_ratio_bound(self):
        for width in (8, 12):
            for value in (1, 37, 2**(width - 1), 2**width - 2):
                cycles = 2**width
                output = self.simulate(width, [value] * cycles)
                exact = cycles * value / 2**width
                self.assertLessEqual(abs(sum(output) - exact), 1,
                    msg=f"width={width}, value={value}")

    def test_pause_does_not_consume_remainder(self):
        width = 8
        pattern = [37, 201, 93, 17, 240]
        samples = pattern * 4
        expected = dither_model(samples, width)

        # Insert idle beats in the middle of the same valid sequence.
        dut = Dither(width=width)
        sim = Simulator(dut)
        sim.add_clock(Period(MHz=1))

        outputs = []
        async def testbench(ctx):
            for index, value in enumerate(samples):
                if index == len(samples) // 2:
                    for _ in range(17):
                        ctx.set(dut.valid, 0)
                        await ctx.tick()
                        self.assertEqual(ctx.get(dut.output_valid), 0)
                        self.assertEqual(ctx.get(dut.output), 0)
                ctx.set(dut.data, value)
                ctx.set(dut.valid, 1)
                await ctx.tick()
                outputs.append(ctx.get(dut.output))
        sim.add_testbench(testbench)
        sim.run()
        self.assertEqual(outputs, expected)

    def test_adjacent_settings(self):
        samples = [0, 128, 0, 128, 255, 0]
        output = self.simulate(8, samples)
        # The output is registered, so the first beat of a new setting is
        # based on the retained remainder from the previous setting.
        self.assertEqual(output, dither_model(samples, 8))

    def test_stream_aliases(self):
        dut = Dither(width=8)
        sim = Simulator(dut)
        sim.add_clock(Period(MHz=1))

        outputs = []
        async def testbench(ctx):
            ctx.set(dut.i, 128)
            ctx.set(dut.i.valid, 1)
            await ctx.tick()
            outputs.append(ctx.get(dut.o))
        sim.add_testbench(testbench)
        sim.run()
        self.assertEqual(outputs, [0])


if __name__ == "__main__":
    unittest.main()
