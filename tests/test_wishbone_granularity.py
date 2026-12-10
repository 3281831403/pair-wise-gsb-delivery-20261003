# amaranth: UnusedElaboratable=no

import unittest

from amaranth import Module
from amaranth.lib.wiring import flipped
from amaranth.sim import Simulator

from amaranth_soc import wishbone
from amaranth_soc.wishbone import GranularityDecoder
from amaranth_soc.wishbone.sram import WishboneSRAM


class GranularityDecoderTestCase(unittest.TestCase):
    def test_rejects_overlapping_windows(self):
        decoder = GranularityDecoder(addr_width=8, data_width=32, granularity=8)
        first = wishbone.Interface(addr_width=4, data_width=32, granularity=32)
        second = wishbone.Interface(addr_width=4, data_width=32, granularity=8)
        decoder.add(first, addr=0x10, size=8)
        with self.assertRaisesRegex(ValueError, r"overlaps"):
            decoder.add(second, addr=0x14, size=4)

    def test_rejects_out_of_bounds_window(self):
        decoder = GranularityDecoder(addr_width=4, data_width=32, granularity=8)
        sub = wishbone.Interface(addr_width=4, data_width=32, granularity=8)
        with self.assertRaisesRegex(ValueError, r"out of bounds"):
            decoder.add(sub, addr=0x10, size=1)

    def test_rejects_data_width_mismatch(self):
        decoder = GranularityDecoder(addr_width=8, data_width=32, granularity=8)
        sub = wishbone.Interface(addr_width=4, data_width=16, granularity=16)
        with self.assertRaisesRegex(ValueError, r"data width 16"):
            decoder.add(sub, addr=0x00)


class GranularityDecoderSimulationTestCase(unittest.TestCase):
    def _build_sram_system(self, upstream_granularity=8):
        decoder = GranularityDecoder(
            addr_width=8, data_width=32, granularity=upstream_granularity)
        wide = WishboneSRAM(
            size=16, data_width=32, granularity=32,
            init=[0x11223344] * 16)
        byte = WishboneSRAM(
            size=64, data_width=32, granularity=8,
            init=[0x11223344] * 16)
        decoder.add(wide.wb_bus, addr=0x00, size=16)
        decoder.add(byte.wb_bus, addr=0x10, size=16)

        top = Module()
        top.submodules.decoder = decoder
        top.submodules.wide = wide
        top.submodules.byte = byte
        return top, decoder, wide, byte

    def test_wide_boundary_and_byte_retention(self):
        top, decoder, wide, byte = self._build_sram_system()

        async def testbench(ctx):
            await ctx.tick()
            self.assertEqual(ctx.get(wide._mem_data[0]), 0x11223344)
            self.assertEqual(ctx.get(byte._mem_data[0]), 0x11223344)

            for repetition in range(2):
                for select in range(0b1111):
                    ctx.set(decoder.bus.cyc, 1)
                    ctx.set(decoder.bus.stb, 1)
                    ctx.set(decoder.bus.we, 1)
                    ctx.set(decoder.bus.adr, 0)
                    ctx.set(decoder.bus.sel, select)
                    ctx.set(decoder.bus.dat_w, 0xdeadbeef)

                    self.assertEqual(ctx.get(decoder.bus.err), 1)
                    self.assertEqual(ctx.get(decoder.bus.ack), 0)
                    self.assertEqual(ctx.get(wide.wb_bus.cyc), 0)
                    self.assertEqual(ctx.get(wide.wb_bus.stb), 0)
                    self.assertEqual(ctx.get(wide.wb_bus.sel), 0)

                    await ctx.tick()
                    self.assertEqual(ctx.get(decoder.bus.err), 1)
                    self.assertEqual(ctx.get(decoder.bus.ack), 0)
                    self.assertEqual(ctx.get(wide._mem_data[0]), 0x11223344)

                    ctx.set(decoder.bus.cyc, 0)
                    ctx.set(decoder.bus.stb, 0)
                    await ctx.tick()

            ctx.set(decoder.bus.cyc, 1)
            ctx.set(decoder.bus.stb, 1)
            ctx.set(decoder.bus.we, 1)
            ctx.set(decoder.bus.adr, 0)
            ctx.set(decoder.bus.sel, 0b1111)
            ctx.set(decoder.bus.dat_w, 0x12345678)
            self.assertEqual(ctx.get(decoder.bus.ack), 0)
            await ctx.tick()
            self.assertEqual(ctx.get(decoder.bus.ack), 1)
            self.assertEqual(ctx.get(decoder.bus.err), 0)
            self.assertEqual(ctx.get(wide._mem_data[0]), 0x12345678)
            await ctx.tick()
            self.assertEqual(ctx.get(decoder.bus.ack), 0)
            ctx.set(decoder.bus.cyc, 0)
            ctx.set(decoder.bus.stb, 0)
            await ctx.tick()

            byte_writes = (
                (0b0001, 0x000000AA, 0x112233AA),
                (0b0010, 0x0000BB00, 0x1122BBAA),
                (0b0100, 0x00CC0000, 0x11CCBBAA),
                (0b1000, 0xDD000000, 0xDDCCBBAA),
            )
            for select, data, expected in byte_writes:
                ctx.set(decoder.bus.cyc, 1)
                ctx.set(decoder.bus.stb, 1)
                ctx.set(decoder.bus.we, 1)
                ctx.set(decoder.bus.adr, 0x10)
                ctx.set(decoder.bus.sel, select)
                ctx.set(decoder.bus.dat_w, data)
                await ctx.tick()
                self.assertEqual(ctx.get(decoder.bus.ack), 1)
                self.assertEqual(ctx.get(decoder.bus.err), 0)
                self.assertEqual(ctx.get(byte._mem_data[0]), expected)
                await ctx.tick()
                ctx.set(decoder.bus.cyc, 0)
                ctx.set(decoder.bus.stb, 0)
                await ctx.tick()

            ctx.set(decoder.bus.cyc, 1)
            ctx.set(decoder.bus.stb, 1)
            ctx.set(decoder.bus.we, 0)
            ctx.set(decoder.bus.adr, 0x10)
            ctx.set(decoder.bus.sel, 0b1111)
            await ctx.tick()
            self.assertEqual(ctx.get(decoder.bus.ack), 1)
            self.assertEqual(ctx.get(decoder.bus.err), 0)
            self.assertEqual(ctx.get(decoder.bus.dat_r), 0xDDCCBBAA)
            await ctx.tick()
            ctx.set(decoder.bus.cyc, 0)
            ctx.set(decoder.bus.stb, 0)
            await ctx.tick()

            ctx.set(decoder.bus.cyc, 1)
            ctx.set(decoder.bus.stb, 1)
            ctx.set(decoder.bus.we, 0)
            ctx.set(decoder.bus.adr, 0)
            ctx.set(decoder.bus.sel, 0b1111)
            await ctx.tick()
            self.assertEqual(ctx.get(decoder.bus.dat_r), 0x12345678)
            await ctx.tick()

        sim = Simulator(top)
        sim.add_clock(1e-6)
        sim.add_testbench(testbench)
        sim.run()

    def test_failure_does_not_disturb_waiting_read_response(self):
        decoder = GranularityDecoder(
            addr_width=8, data_width=32, granularity=8, features={"err"})
        wide = wishbone.Interface(
            addr_width=4, data_width=32, granularity=32, features={"err"})
        byte = wishbone.Interface(
            addr_width=4, data_width=32, granularity=8, features={"err"})
        decoder.add(flipped(wide), addr=0x00, size=16)
        decoder.add(flipped(byte), addr=0x10, size=16)

        async def testbench(ctx):
            ctx.set(byte.dat_r, 0x01234567)
            ctx.set(decoder.bus.cyc, 1)
            ctx.set(decoder.bus.stb, 1)
            ctx.set(decoder.bus.we, 0)
            ctx.set(decoder.bus.adr, 0x10)
            ctx.set(decoder.bus.sel, 0b1111)
            self.assertEqual(ctx.get(decoder.bus.dat_r), 0x01234567)
            self.assertEqual(ctx.get(decoder.bus.ack), 0)
            self.assertEqual(ctx.get(decoder.bus.err), 0)

            ctx.set(decoder.bus.adr, 0x00)
            ctx.set(decoder.bus.sel, 0b0010)
            self.assertEqual(ctx.get(decoder.bus.err), 1)
            self.assertEqual(ctx.get(decoder.bus.ack), 0)
            self.assertEqual(ctx.get(wide.cyc), 0)
            self.assertEqual(ctx.get(wide.stb), 0)
            self.assertEqual(ctx.get(byte.dat_r), 0x01234567)

            ctx.set(decoder.bus.adr, 0x10)
            ctx.set(decoder.bus.sel, 0b1111)
            self.assertEqual(ctx.get(decoder.bus.dat_r), 0x01234567)
            ctx.set(byte.ack, 1)
            self.assertEqual(ctx.get(decoder.bus.ack), 1)
            self.assertEqual(ctx.get(decoder.bus.err), 0)

        sim = Simulator(decoder)
        sim.add_testbench(testbench)
        sim.run()

    def test_coarse_and_fine_select_translation(self):
        decoder = GranularityDecoder(
            addr_width=8, data_width=32, granularity=16, features={"err"})
        wide = wishbone.Interface(
            addr_width=4, data_width=32, granularity=32, features={"err"})
        fine = wishbone.Interface(
            addr_width=4, data_width=32, granularity=8, features={"err"})
        decoder.add(flipped(wide), addr=0x00, size=16)
        decoder.add(flipped(fine), addr=0x10, size=16)

        async def testbench(ctx):
            ctx.set(decoder.bus.cyc, 1)
            ctx.set(decoder.bus.stb, 1)
            ctx.set(decoder.bus.we, 1)

            ctx.set(decoder.bus.adr, 0x00)
            ctx.set(decoder.bus.sel, 0b11)
            self.assertEqual(ctx.get(wide.sel), 1)
            self.assertEqual(ctx.get(decoder.bus.err), 0)

            ctx.set(decoder.bus.sel, 0b01)
            self.assertEqual(ctx.get(decoder.bus.err), 1)
            self.assertEqual(ctx.get(wide.cyc), 0)

            ctx.set(decoder.bus.adr, 0x10)
            ctx.set(decoder.bus.sel, 0b01)
            self.assertEqual(ctx.get(fine.sel), 0b0011)
            self.assertEqual(ctx.get(decoder.bus.err), 0)
            ctx.set(decoder.bus.sel, 0b10)
            self.assertEqual(ctx.get(fine.sel), 0b1100)

        sim = Simulator(decoder)
        sim.add_testbench(testbench)
        sim.run()


if __name__ == "__main__":
    unittest.main()
