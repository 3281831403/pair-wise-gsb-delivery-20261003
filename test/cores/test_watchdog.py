#
# This file is part of LiteX.
#
# Copyright (c) 2026 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

import unittest

from migen import *

from litex.soc.cores.watchdog import Watchdog


# Control register bit offsets (mirror Watchdog._control fields).
FEED         = 1 << 0
ENABLE       = 1 << 8
RESET        = 1 << 16
PAUSE_HALTED = 1 << 24


class TestWatchdog(unittest.TestCase):
    def test_expires_after_cycles(self):
        dut = Watchdog(width=16)
        cycles_val = 20

        def gen():
            yield from dut._cycles.write(cycles_val)
            # Feed+enable: reload to `cycles_val` and start counting.
            yield from dut._control.write(ENABLE | FEED)

            ticks = 0
            while (yield dut.execute) == 0:
                ticks += 1
                self.assertLess(ticks, cycles_val + 32, "execute never asserted")
                yield
            # After execute asserts, the event must also latch.
            yield
            self.assertEqual((yield dut.ev.wdt.pending), 1)
        run_simulation(dut, gen())

    def test_feeding_keeps_quiet(self):
        dut = Watchdog(width=16)
        cycles_val = 20

        def gen():
            yield from dut._cycles.write(cycles_val)
            yield from dut._control.write(ENABLE | FEED)
            # Feed every few cycles for a duration much longer than cycles_val.
            for _ in range(4):
                for _ in range(cycles_val // 2):
                    yield
                    self.assertEqual((yield dut.execute), 0)
                yield from dut._control.write(ENABLE | FEED)
            self.assertEqual((yield dut.ev.wdt.pending), 0)
        run_simulation(dut, gen())

    def test_disabled_does_not_expire(self):
        dut = Watchdog(width=16)

        def gen():
            yield from dut._cycles.write(8)
            # Feed to preload remaining but keep enable=0.
            yield from dut._control.write(FEED)
            for _ in range(64):
                yield
                self.assertEqual((yield dut.execute), 0)
            self.assertEqual((yield dut.ev.wdt.pending), 0)
        run_simulation(dut, gen())

    def test_reload_after_expiry(self):
        dut = Watchdog(width=16)
        cycles_val = 12

        def gen():
            yield from dut._cycles.write(cycles_val)
            yield from dut._control.write(ENABLE | FEED)

            # Wait for first expiry.
            while (yield dut.execute) == 0:
                yield

            # Feed again; execute should drop once the reload propagates.
            yield from dut._control.write(ENABLE | FEED)
            timeout = 0
            while (yield dut.execute) == 1:
                timeout += 1
                self.assertLess(timeout, 16, "execute did not drop after feed")
                yield

            # And then re-expire after another full count-down.
            ticks = 0
            while (yield dut.execute) == 0:
                ticks += 1
                self.assertLess(ticks, cycles_val + 32, "did not re-expire")
                yield
        run_simulation(dut, gen())

    def test_feed_on_last_tick_does_not_expire(self):
        crg_rst = Signal()
        dut = Watchdog(width=16, crg_rst=crg_rst, reset_delay=0)
        cycles_val = 12

        def gen():
            yield from dut._cycles.write(cycles_val)
            yield from dut._control.write(ENABLE | RESET | FEED)

            # Wait for the last count and feed it before execute can assert.
            timeout = 0
            while (yield dut._remaining.status) != 1:
                timeout += 1
                self.assertLess(timeout, cycles_val + 32, "countdown did not reach 1")
                yield
            yield from dut._control.write(ENABLE | RESET | FEED)

            for _ in range(cycles_val):
                self.assertEqual((yield dut.execute), 0)
                self.assertEqual((yield dut.ev.wdt.pending), 0)
                self.assertEqual((yield crg_rst), 0)
                yield
        run_simulation(dut, gen())

    def test_late_feed_does_not_cancel_timeout(self):
        crg_rst = Signal()
        dut = Watchdog(width=16, crg_rst=crg_rst, reset_delay=3)
        cycles_val = 8

        def gen():
            yield from dut._cycles.write(cycles_val)
            yield from dut._control.write(ENABLE | RESET | FEED)

            timeout = 0
            while (yield dut.execute) == 0:
                timeout += 1
                self.assertLess(timeout, cycles_val + 32, "execute never asserted")
                yield

            # Feeding after the timeout reloads the count but must not hide/cancel it.
            yield from dut._control.write(ENABLE | RESET | FEED)
            self.assertEqual((yield dut.execute), 1)

            timeout = 0
            while (yield crg_rst) == 0:
                timeout += 1
                self.assertLess(timeout, 16, "late feed canceled the reset")
                yield
        run_simulation(dut, gen())

    def test_disable_reenable_does_not_reuse_timeout(self):
        crg_rst = Signal()
        reset_delay = 2
        dut = Watchdog(width=16, crg_rst=crg_rst, reset_delay=reset_delay)
        cycles_val = 8

        def gen():
            yield from dut._cycles.write(cycles_val)
            yield from dut._control.write(ENABLE | RESET | FEED)

            timeout = 0
            while (yield dut.execute) == 0:
                timeout += 1
                self.assertLess(timeout, cycles_val + 32, "execute never asserted")
                yield

            # Disabling acknowledges/drops the old timeout...
            yield from dut._control.write(RESET)
            yield
            self.assertEqual((yield dut.execute), 0)

            # ...and re-enabling starts a new countdown instead of reusing it.
            yield from dut._control.write(ENABLE | RESET)
            for _ in range(reset_delay + 1):
                self.assertEqual((yield dut.execute), 0)
                self.assertEqual((yield crg_rst), 0)
                yield
        run_simulation(dut, gen())

    def test_initial_cycles_starts_at_reset(self):
        cycles_val = 20
        dut = Watchdog(width=16, initial_cycles=cycles_val)

        def gen():
            # Enabled, in reset mode and paused when halted at reset, without any CSR write.
            self.assertEqual((yield dut._control.storage), ENABLE | RESET | PAUSE_HALTED)
            self.assertEqual((yield dut._cycles.storage), cycles_val)
            ticks = 0
            while (yield dut.execute) == 0:
                ticks += 1
                self.assertLess(ticks, cycles_val + 32, "execute never asserted")
                yield
            self.assertGreaterEqual(ticks, cycles_val)
        run_simulation(dut, gen())

    def test_initial_cycles_feed_and_disable(self):
        cycles_val = 20
        dut = Watchdog(width=16, initial_cycles=cycles_val)

        def gen():
            # Feeding reloads initial_cycles and keeps it quiet.
            control = (yield dut._control.storage)
            for _ in range(4):
                for _ in range(cycles_val // 2):
                    yield
                    self.assertEqual((yield dut.execute), 0)
                yield from dut._control.write(control | FEED)
            # Disabling stops it.
            yield from dut._control.write(0)
            for _ in range(4*cycles_val):
                yield
                self.assertEqual((yield dut.execute), 0)
        run_simulation(dut, gen())

    def test_initial_cycles_default_is_disabled(self):
        dut = Watchdog(width=16)

        def gen():
            self.assertEqual((yield dut._control.storage), 0)
            for _ in range(64):
                yield
                self.assertEqual((yield dut.execute), 0)
        run_simulation(dut, gen())

    def test_initial_cycles_must_fit_width(self):
        Watchdog(width=8, initial_cycles=2**8 - 1)
        with self.assertRaises(AssertionError):
            Watchdog(width=8, initial_cycles=2**8)


if __name__ == "__main__":
    unittest.main()
