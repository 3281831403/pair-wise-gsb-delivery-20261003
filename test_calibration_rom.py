import unittest

from amaranth.sim import Simulator, Period

from calibration_rom import CalibrationROM


WIDTH = 8
DEPTH = 16


def default_table():
    return [0x40 + i for i in range(DEPTH)]


def table_a():
    return [0xA0 + i for i in range(DEPTH)]


def table_b():
    # Shares one coefficient value with table A so the version output has to
    # do real work to tell the generations apart.
    values = [0xB0 + i for i in range(DEPTH)]
    values[3] = table_a()[3]
    return values


def make_dut():
    return CalibrationROM(width=WIDTH, depth=DEPTH, init=default_table())


class CalibrationROMTestBase(unittest.TestCase):
    def simulate(self, dut, process):
        sim = Simulator(dut)
        sim.add_clock(Period(MHz=10))
        sim.add_testbench(process)
        sim.run()


class CalibrationROMTests(CalibrationROMTestBase):
    async def _read(self, ctx, dut, addr):
        ctx.set(dut.addr, addr)
        await ctx.tick()
        return ctx.get(dut.data), ctx.get(dut.version)

    async def _start(self, ctx, dut):
        ctx.set(dut.start, 1)
        await ctx.tick()
        ctx.set(dut.start, 0)

    async def _write(self, ctx, dut, addr, data):
        ctx.set(dut.write_addr, addr)
        ctx.set(dut.write_data, data)
        ctx.set(dut.write_en, 1)
        await ctx.tick()
        ctx.set(dut.write_en, 0)
        await ctx.tick()

    async def _pulse(self, ctx, dut, signal):
        ctx.set(signal, 1)
        await ctx.tick()
        result = None
        if signal is dut.commit:
            result = (ctx.get(dut.commit_ack), ctx.get(dut.commit_err))
        ctx.set(signal, 0)
        await ctx.tick()
        return result

    async def _commit(self, ctx, dut):
        return await self._pulse(ctx, dut, dut.commit)

    def test_construction_checks(self):
        with self.assertRaises(ValueError):
            CalibrationROM(width=8, depth=12, init=[0] * 12)
        with self.assertRaises(ValueError):
            CalibrationROM(width=8, depth=16, init=[0] * 15)
        with self.assertRaises(ValueError):
            CalibrationROM(width=0, depth=16, init=[0] * 16)

    def test_default_table_visible_after_reset(self):
        dut = make_dut()

        async def testbench(ctx):
            expected = default_table()
            for addr in range(DEPTH):
                data, version = await self._read(ctx, dut, addr)
                self.assertEqual(data, expected[addr])
                self.assertEqual(version, 0)
            self.assertEqual(ctx.get(dut.loading), 0)
            self.assertEqual(ctx.get(dut.active_version), 0)

        self.simulate(dut, testbench)

    def test_partial_load_is_never_visible(self):
        dut = make_dut()

        async def testbench(ctx):
            await self._start(ctx, dut)
            # Only the first few words of the new table are written.
            for addr in range(DEPTH // 2):
                await self._write(ctx, dut, addr, table_a()[addr])
                # Interleaved reads must keep returning the complete old table.
                data, _ = await self._read(ctx, dut, addr)
                self.assertEqual(data, default_table()[addr])
            # A premature commit must be rejected.
            ack, err = await self._commit(ctx, dut)
            self.assertEqual((ack, err), (0, 1))
            self.assertEqual(ctx.get(dut.loading), 1)
            for addr in range(DEPTH):
                data, version = await self._read(ctx, dut, addr)
                self.assertEqual(data, default_table()[addr])
                self.assertEqual(version, 0)

        self.simulate(dut, testbench)

    def test_commit_missing_last_word_is_rejected(self):
        dut = make_dut()

        async def testbench(ctx):
            await self._start(ctx, dut)
            values = table_a()
            for addr in range(DEPTH - 1):
                await self._write(ctx, dut, addr, values[addr])
            ack, err = await self._commit(ctx, dut)
            self.assertEqual((ack, err), (0, 1))
            for addr in range(DEPTH):
                data, _ = await self._read(ctx, dut, addr)
                self.assertEqual(data, default_table()[addr])

        self.simulate(dut, testbench)

    def test_duplicate_write_cannot_complete_a_session(self):
        dut = make_dut()

        async def testbench(ctx):
            await self._start(ctx, dut)
            values = table_a()
            for addr in range(DEPTH - 1):
                await self._write(ctx, dut, addr, values[addr])
            # Re-write an early position instead of covering the last one.
            await self._write(ctx, dut, 0, values[0] ^ 0xFF)
            ack, err = await self._commit(ctx, dut)
            self.assertEqual((ack, err), (0, 1))
            data, _ = await self._read(ctx, dut, 0)
            self.assertEqual(data, default_table()[0])

            # Even a fully covered table plus one duplicated write is rejected.
            await self._write(ctx, dut, DEPTH - 1, values[DEPTH - 1])
            await self._write(ctx, dut, 0, values[0])
            ack, err = await self._commit(ctx, dut)
            self.assertEqual((ack, err), (0, 1))

        self.simulate(dut, testbench)

    def test_cancel_discards_session(self):
        dut = make_dut()

        async def testbench(ctx):
            await self._start(ctx, dut)
            for addr in range(DEPTH):
                await self._write(ctx, dut, addr, table_a()[addr])
            await self._pulse(ctx, dut, dut.cancel)
            self.assertEqual(ctx.get(dut.loading), 0)
            for addr in range(DEPTH):
                data, version = await self._read(ctx, dut, addr)
                self.assertEqual(data, default_table()[addr])
                self.assertEqual(version, 0)
            # A commit without an active session is an error, not an update.
            ack, err = await self._commit(ctx, dut)
            self.assertEqual((ack, err), (0, 1))

        self.simulate(dut, testbench)

    def test_valid_commit_publishes_new_table(self):
        dut = make_dut()

        async def testbench(ctx):
            await self._start(ctx, dut)
            values = table_a()
            for addr in range(DEPTH):
                await self._write(ctx, dut, addr, values[addr])
            ack, err = await self._commit(ctx, dut)
            self.assertEqual((ack, err), (1, 0))
            self.assertEqual(ctx.get(dut.loading), 0)
            self.assertEqual(ctx.get(dut.active_version), 1)
            for addr in range(DEPTH):
                data, version = await self._read(ctx, dut, addr)
                self.assertEqual(data, values[addr])
                self.assertEqual(version, 1)

        self.simulate(dut, testbench)

    def test_version_distinguishes_identical_coefficients(self):
        dut = make_dut()

        async def testbench(ctx):
            values = table_b()
            await self._start(ctx, dut)
            for addr in range(DEPTH):
                await self._write(ctx, dut, addr, values[addr])
            ack, _ = await self._commit(ctx, dut)
            self.assertEqual(ack, 1)
            data, version = await self._read(ctx, dut, 3)
            self.assertEqual(data, table_b()[3])
            self.assertEqual(data, table_a()[3])  # identical coefficient value
            self.assertEqual(version, 1)         # different generation

        self.simulate(dut, testbench)

    def test_second_generation_and_ping_pong(self):
        dut = make_dut()

        async def testbench(ctx):
            for generation, values in enumerate((table_a(), table_b()), start=1):
                await self._start(ctx, dut)
                for addr in range(DEPTH):
                    await self._write(ctx, dut, addr, values[addr])
                ack, err = await self._commit(ctx, dut)
                self.assertEqual((ack, err), (1, 0))
                for addr in range(DEPTH):
                    data, version = await self._read(ctx, dut, addr)
                    self.assertEqual(data, values[addr])
                    self.assertEqual(version, generation)

        self.simulate(dut, testbench)

    def test_failed_load_after_commit_keeps_live_table(self):
        dut = make_dut()

        async def testbench(ctx):
            await self._start(ctx, dut)
            for addr in range(DEPTH):
                await self._write(ctx, dut, addr, table_a()[addr])
            await self._commit(ctx, dut)

            # A second, invalid load must not damage the committed table.
            await self._start(ctx, dut)
            for addr in range(DEPTH // 2):
                await self._write(ctx, dut, addr, table_b()[addr])
            ack, err = await self._commit(ctx, dut)
            self.assertEqual((ack, err), (0, 1))
            for addr in range(DEPTH):
                data, version = await self._read(ctx, dut, addr)
                self.assertEqual(data, table_a()[addr])
                self.assertEqual(version, 1)

        self.simulate(dut, testbench)

    def test_back_to_back_reads_have_fixed_latency(self):
        dut = make_dut()

        async def testbench(ctx):
            ctx.set(dut.addr, 0)
            await ctx.tick()
            for addr in range(DEPTH):
                ctx.set(dut.addr, addr)
                await ctx.tick()
                self.assertEqual(ctx.get(dut.data), default_table()[addr])

        self.simulate(dut, testbench)

    def test_reads_continue_during_full_load(self):
        dut = make_dut()

        async def testbench(ctx):
            await self._start(ctx, dut)
            values = table_a()
            for addr in range(DEPTH):
                # Issue a write and a read in the same cycle.
                ctx.set(dut.write_addr, addr)
                ctx.set(dut.write_data, values[addr])
                ctx.set(dut.write_en, 1)
                ctx.set(dut.addr, addr)
                await ctx.tick()
                ctx.set(dut.write_en, 0)
                self.assertEqual(ctx.get(dut.data), default_table()[addr])
            ack, _ = await self._commit(ctx, dut)
            self.assertEqual(ack, 1)
            for addr in range(DEPTH):
                data, version = await self._read(ctx, dut, addr)
                self.assertEqual(data, values[addr])
                self.assertEqual(version, 1)

        self.simulate(dut, testbench)

    def test_post_commit_read_needs_no_extra_wait(self):
        dut = make_dut()

        async def testbench(ctx):
            await self._start(ctx, dut)
            for addr in range(DEPTH):
                await self._write(ctx, dut, addr, table_a()[addr])
            ack, _ = await self._commit(ctx, dut)
            self.assertEqual(ack, 1)
            # The very next normal read, at the fixed one-cycle latency,
            # already returns the new generation.
            data, version = await self._read(ctx, dut, 5)
            self.assertEqual((data, version), (table_a()[5], 1))

        self.simulate(dut, testbench)

    def test_restarting_a_session_discards_partial_shadow(self):
        dut = make_dut()

        async def testbench(ctx):
            await self._start(ctx, dut)
            for addr in range(DEPTH // 2):
                await self._write(ctx, dut, addr, table_a()[addr])
            # Start over with a fresh, complete table.
            await self._start(ctx, dut)
            values = table_b()
            for addr in range(DEPTH):
                await self._write(ctx, dut, addr, values[addr])
            ack, err = await self._commit(ctx, dut)
            self.assertEqual((ack, err), (1, 0))
            for addr in range(DEPTH):
                data, version = await self._read(ctx, dut, addr)
                self.assertEqual(data, values[addr])
                self.assertEqual(version, 1)

    def test_write_without_session_is_ignored(self):
        dut = make_dut()

        async def testbench(ctx):
            for addr in range(DEPTH):
                await self._write(ctx, dut, addr, table_a()[addr])
            # No session was ever opened, so nothing changed.
            for addr in range(DEPTH):
                data, version = await self._read(ctx, dut, addr)
                self.assertEqual(data, default_table()[addr])
                self.assertEqual(version, 0)
            ack, err = await self._commit(ctx, dut)
            self.assertEqual((ack, err), (0, 1))

        self.simulate(dut, testbench)

    def test_empty_session_commit_is_rejected(self):
        dut = make_dut()

        async def testbench(ctx):
            await self._start(ctx, dut)
            ack, err = await self._commit(ctx, dut)
            self.assertEqual((ack, err), (0, 1))
            self.assertEqual(ctx.get(dut.loading), 1)
            for addr in range(DEPTH):
                data, version = await self._read(ctx, dut, addr)
                self.assertEqual(data, default_table()[addr])
                self.assertEqual(version, 0)

        self.simulate(dut, testbench)

    def test_read_in_flight_keeps_old_generation_across_commit(self):
        dut = make_dut()

        async def testbench(ctx):
            await self._start(ctx, dut)
            values = table_a()
            for addr in range(DEPTH):
                await self._write(ctx, dut, addr, values[addr])

            # Drive the commit and a read request on the same cycle.  The
            # request was accepted against the old generation, so it must come
            # back with the old table even though the swap happens this edge.
            ctx.set(dut.commit, 1)
            ctx.set(dut.addr, 7)
            await ctx.tick()
            ctx.set(dut.commit, 0)
            self.assertEqual(ctx.get(dut.commit_ack), 1)
            self.assertEqual(ctx.get(dut.data), default_table()[7])
            self.assertEqual(ctx.get(dut.version), 0)

            # The following read observes the new generation at fixed latency.
            data, version = await self._read(ctx, dut, 7)
            self.assertEqual((data, version), (values[7], 1))

        self.simulate(dut, testbench)


if __name__ == "__main__":
    unittest.main(verbosity=2)
