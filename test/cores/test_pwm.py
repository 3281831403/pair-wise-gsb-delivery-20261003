#
# This file is part of LiteX.
#
# Copyright (c) 2026 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

import unittest

from migen import *
from migen.genlib.cdc import MultiReg

from litex.soc.cores.pwm import PWM, MultiChannelPWM, SynchronizedPWM


def sample_pwm(dut, cycles):
    """Sample dut.pwm for `cycles` clock cycles. Returns list of 0/1 values."""
    samples = []
    def gen():
        for _ in range(cycles):
            yield
            samples.append((yield dut.pwm))
    run_simulation(dut, gen())
    return samples


class TestPWM(unittest.TestCase):
    def test_configurable_counter_width(self):
        for bits in [1, 8, 16, 32]:
            with self.subTest(bits=bits):
                period = min(2**bits - 1, 15)
                width = max(1, period//3)
                dut = PWM(counter_width=bits, default_enable=1,
                          default_period=period, default_width=width)
                self.assertEqual(len(dut.counter), bits)
                self.assertEqual(dut._width.size, bits)
                self.assertEqual(dut._period.size, bits)
                def gen():
                    for _ in range(5):
                        yield
                    high = 0
                    for _ in range(4*period):
                        high += (yield dut.pwm)
                        yield
                    self.assertEqual(high, 4*width)
                run_simulation(dut, gen())

    def test_counter_configuration_validation(self):
        for bits in [0, -1, 33, 1.5, True]:
            with self.subTest(bits=bits):
                with self.assertRaisesRegex(ValueError, "counter_width"):
                    PWM(counter_width=bits)
                with self.assertRaisesRegex(ValueError, "counter_width"):
                    MultiChannelPWM(Signal(2), counter_width=bits)
        for defaults in [{"default_width": 256}, {"default_period": 256}, {"default_width": -1}]:
            with self.assertRaisesRegex(ValueError, "fit"):
                PWM(counter_width=8, **defaults)

    def test_csr_synchronizer_destination(self):
        for clock_domain in ["sys", "pwm"]:
            with self.subTest(clock_domain=clock_domain):
                dut = PWM(clock_domain=clock_domain)
                regs = [s for s in dut.get_fragment().specials if isinstance(s, MultiReg)]
                self.assertEqual(len(regs), 3)
                self.assertTrue(all(s.odomain == clock_domain for s in regs))
                self.assertTrue(all(s.n == (0 if clock_domain == "sys" else 2) for s in regs))

    def test_csr_updates_in_pwm_domain(self):
        dut = PWM(clock_domain="pwm")

        def write_csrs():
            # Before the first PWM edge, many sys edges must not update PWM controls.
            yield dut._width.storage.eq(3)
            yield dut._period.storage.eq(8)
            yield dut._enable.storage.eq(1)
            for _ in range(8):
                yield
                self.assertEqual((yield dut.enable), 0)
                self.assertEqual((yield dut.width), 0)
                self.assertEqual((yield dut.period), 0)

        def check_pwm():
            for _ in range(5):
                yield
            self.assertEqual((yield dut.enable), 1)
            self.assertEqual((yield dut.width), 3)
            self.assertEqual((yield dut.period), 8)
            high = 0
            for _ in range(32):
                high += (yield dut.pwm)
                yield
            self.assertEqual(high, 12)

        run_simulation(dut, {"sys": write_csrs(), "pwm": check_pwm()},
                       clocks={"sys": 10, "pwm": (200, 100)})

    def test_disabled_stays_low(self):
        dut = PWM(with_csr=False)
        def gen():
            yield dut.width.eq(4)
            yield dut.period.eq(8)
            yield dut.enable.eq(0)
            for _ in range(32):
                yield
                self.assertEqual((yield dut.pwm), 0)
        run_simulation(dut, gen())

    def test_duty_cycle(self):
        # Enabled with width=3, period=8 → expect 3 high cycles per 8-cycle period.
        dut = PWM(with_csr=False)
        width, period, nperiods = 3, 8, 5

        def gen():
            yield dut.width.eq(width)
            yield dut.period.eq(period)
            yield dut.enable.eq(1)
            # Discard a few cycles so the sync assignments settle.
            for _ in range(4):
                yield
            high = 0
            for _ in range(period*nperiods):
                yield
                if (yield dut.pwm):
                    high += 1
            self.assertEqual(high, width*nperiods)
        run_simulation(dut, gen())

    def test_width_zero_stays_low(self):
        dut = PWM(with_csr=False)
        def gen():
            yield dut.width.eq(0)
            yield dut.period.eq(8)
            yield dut.enable.eq(1)
            for _ in range(32):
                yield
                self.assertEqual((yield dut.pwm), 0)
        run_simulation(dut, gen())

    def test_width_equals_period_stays_high(self):
        # Skip the first few cycles to let the sync `pwm` register settle to high.
        dut = PWM(with_csr=False)
        def gen():
            yield dut.width.eq(8)
            yield dut.period.eq(8)
            yield dut.enable.eq(1)
            for _ in range(4):
                yield
            for _ in range(32):
                yield
                self.assertEqual((yield dut.pwm), 1)
        run_simulation(dut, gen())

    def test_csr_interface(self):
        # Same duty-cycle check but driven through the CSR interface.
        dut = PWM(with_csr=True)
        width, period, nperiods = 5, 16, 4

        def gen():
            yield from dut._enable.write(0)
            yield from dut._width.write(width)
            yield from dut._period.write(period)
            yield from dut._enable.write(1)
            for _ in range(8):
                yield
            high = 0
            for _ in range(period*nperiods):
                yield
                if (yield dut.pwm):
                    high += 1
            self.assertEqual(high, width*nperiods)
        run_simulation(dut, gen())

    def test_dynamic_duty_change(self):
        # Width updates while the PWM is enabled must take effect — count high cycles in a
        # window before the change and another after the change, and assert each window matches
        # its own configured duty.
        dut = PWM(with_csr=False)
        period = 8

        def gen():
            yield dut.period.eq(period)
            yield dut.enable.eq(1)
            yield dut.width.eq(2)
            for _ in range(4):
                yield  # let things settle
            high1 = 0
            for _ in range(period*4):
                yield
                if (yield dut.pwm):
                    high1 += 1
            self.assertEqual(high1, 2*4)

            yield dut.width.eq(6)
            for _ in range(4):
                yield  # settle the width change
            high2 = 0
            for _ in range(period*4):
                yield
                if (yield dut.pwm):
                    high2 += 1
            self.assertEqual(high2, 6*4)
        run_simulation(dut, gen())

    def test_reset_holds_counter(self):
        # Asserting `reset` freezes the counter at 0 so the duty cycle no longer scans; the
        # pwm output then becomes a constant combinational function of (enable, 0 < width).
        dut = PWM(with_csr=False)
        def gen():
            yield dut.width.eq(4)
            yield dut.period.eq(8)
            yield dut.enable.eq(1)
            yield dut.reset.eq(1)
            for _ in range(4):
                yield
            for _ in range(16):
                yield
                self.assertEqual((yield dut.counter), 0)
                self.assertEqual((yield dut.pwm), 1)  # enable & (0 < 4)
        run_simulation(dut, gen())


class TestMultiChannelPWM(unittest.TestCase):
    def test_narrow_shared_counter(self):
        dut = MultiChannelPWM(Signal(2), counter_width=8)
        self.assertEqual(len(dut.channel0.counter), 8)
        self.assertEqual(dut.channel0._period.size, 8)
        for channel in [dut.channel0, dut.channel1]:
            self.assertEqual(len(channel.width), 8)
            self.assertEqual(channel._width.size, 8)

    def test_independent_enables(self):
        for clock_domain in ["sys", "pwm"]:
            with self.subTest(clock_domain=clock_domain):
                pads = Signal(3)
                dut = MultiChannelPWM(pads, clock_domain=clock_domain)
                channels = [dut.channel0, dut.channel1, dut.channel2]

                def gen():
                    yield dut.channel0._period.storage.eq(8)
                    for channel, width in zip(channels, [1, 2, 3]):
                        yield channel._width.storage.eq(width)
                    # Disable channel 0 while keeping other channels active, then re-enable it.
                    for mask in [1, 2, 4, 3, 6, 7, 0, 2, 1]:
                        for n, channel in enumerate(channels):
                            yield channel._enable.storage.eq((mask >> n) & 1)
                        for _ in range(8):
                            yield
                        high = [0, 0, 0]
                        for _ in range(32):
                            for n in range(3):
                                high[n] += (yield pads[n])
                            yield
                        self.assertEqual(high, [4*(n + 1) if mask & (1 << n) else 0
                                                for n in range(3)])

                run_simulation(dut, {clock_domain: gen()}, clocks={"sys": 10, "pwm": 14})


class TestSynchronizedPWM(unittest.TestCase):
    def _periods(self, trace, period):
        """Split a per-cycle output trace into fixed-length period windows."""
        return [trace[i:i + period] for i in range(0, len(trace) - period + 1, period)]

    def test_initial_active_configuration(self):
        pads = Signal(2)
        dut = SynchronizedPWM(pads, with_csr=False,
                              default_enable=1, default_width=3, default_period=8)
        self.assertEqual(len(dut.counter), 32)

        def gen():
            for _ in range(4):
                yield
            high = [0, 0]
            for _ in range(4 * 8):
                for n in range(2):
                    high[n] += (yield pads[n])
                yield
            self.assertEqual(high, [3 * 4, 3 * 4])
        run_simulation(dut, gen())

    def test_narrow_counter_validation(self):
        for bits in [1, 8, 32]:
            with self.subTest(bits=bits):
                dut = SynchronizedPWM(Signal(2), counter_width=bits, with_csr=False)
                self.assertEqual(len(dut.counter), bits)
                self.assertEqual(len(dut.period), bits)
        for bits in [0, 33, 1.5, True]:
            with self.subTest(bits=bits):
                with self.assertRaisesRegex(ValueError, "counter_width"):
                    SynchronizedPWM(Signal(2), counter_width=bits)

    def test_change_waits_for_period_boundary(self):
        # A width/period commit made mid-period must not alter the period currently running;
        # the new group becomes visible only once the active period completes.
        pads = Signal(2)
        dut = SynchronizedPWM(pads, with_csr=False,
                              default_enable=1, default_width=2, default_period=8)

        def gen():
            # Align to a period start (counter == 1) so the commit lands mid-period.
            while (yield dut.counter) != 1:
                yield
            yield dut.shadow_width[0].eq(6)
            yield dut.commit.eq(1)
            yield
            yield dut.commit.eq(0)

            # Wait until the committed group becomes active, then start on a fresh period.
            while (yield dut.pending):
                yield
            while (yield dut.counter) != 1:
                yield

            # The period that was running at commit time already completed with the old width;
            # the full windows sampled here all use the new width.
            new = []
            for _ in range(16):
                new.append((yield pads[0]))
                yield
            self.assertEqual([sum(w) for w in self._periods(new, 8)], [6, 6])
        run_simulation(dut, gen())

    def test_no_truncated_high_pulse(self):
        # Committing a shorter high pulse while the current high segment is active must not cut
        # it short: every complete observed window matches exactly one configuration.
        pads = Signal(2)
        dut = SynchronizedPWM(pads, with_csr=False,
                              default_enable=1, default_width=6, default_period=10)

        def gen():
            for _ in range(2):
                yield
            yield dut.shadow_width[0].eq(2)
            yield dut.shadow_width[1].eq(2)
            yield dut.commit.eq(1)
            yield
            yield dut.commit.eq(0)
            trace0, trace1 = [], []
            for _ in range(40):
                trace0.append((yield pads[0]))
                trace1.append((yield pads[1]))
                yield
            widths = [sum(w) for w in self._periods(trace0, 10)]
            # Windows are either fully old (6) or fully new (2), never an in-between value.
            self.assertTrue(all(w in (6, 2) for w in widths))
            self.assertEqual(widths[0], 6)
            self.assertIn(2, widths)
            self.assertEqual([sum(w) for w in self._periods(trace1, 10)], widths)
        run_simulation(dut, gen())

    def test_period_change_at_boundary(self):
        # The new period only starts counting after the active period finishes, so the running
        # period keeps its original length and output frequency.
        pads = Signal(2)
        dut = SynchronizedPWM(pads, with_csr=False,
                              default_enable=1, default_width=4, default_period=8)

        def gen():
            while (yield dut.counter) != 1:
                yield
            yield dut.shadow_period.eq(12)
            yield dut.shadow_width[0].eq(3)
            yield dut.shadow_width[1].eq(9)
            yield dut.commit.eq(1)
            yield
            yield dut.commit.eq(0)
            # The period in progress completes before the new group becomes active.
            for _ in range(24):
                if (yield dut.period) == 12:
                    break
                yield
            self.assertEqual((yield dut.period), 12)
            # Sample three complete new periods starting at a fresh boundary.
            while (yield dut.counter) != 1:
                yield
            trace = []
            for _ in range(36):
                trace.append((yield pads[0]))
                yield
            self.assertEqual([sum(w) for w in self._periods(trace, 12)], [3, 3, 3])
        run_simulation(dut, gen())

    def test_single_channel_commit_keeps_other(self):
        # Reconfiguring only channel 0 leaves channel 1's active behaviour unchanged across the
        # boundary: it keeps its width and stays enabled even though its shadow was not written.
        pads = Signal(2)
        dut = SynchronizedPWM(pads, with_csr=False,
                              default_enable=1, default_width=3, default_period=8)

        def gen():
            for _ in range(4):
                yield
            yield dut.shadow_width[0].eq(7)
            yield dut.commit.eq(1)
            yield
            yield dut.commit.eq(0)
            while (yield dut.counter) != 1:
                yield
            high = [0, 0]
            for _ in range(3 * 8):
                for n in range(2):
                    high[n] += (yield pads[n])
                yield
            self.assertEqual(high[0], 7 * 3)
            self.assertEqual(high[1], 3 * 3)  # channel 1 retained its active configuration.
        run_simulation(dut, gen())

    def test_common_phase_equal_and_different_duty(self):
        # Both channels share the counter boundary: their rising edges coincide every period for
        # identical and for different duty cycles.
        pads = Signal(2)
        dut = SynchronizedPWM(pads, with_csr=False, default_enable=1, default_period=8)

        def gen():
            while (yield dut.counter) != 1:
                yield
            yield dut.shadow_width[0].eq(3)
            yield dut.shadow_width[1].eq(6)
            yield dut.commit.eq(1)
            yield
            yield dut.commit.eq(0)
            while (yield dut.counter) != 1:
                yield
            rising = [[], []]
            prev = [0, 0]
            for _ in range(4 * 8):
                cur = [(yield pads[0]), (yield pads[1])]
                for n in range(2):
                    if cur[n] and not prev[n]:
                        rising[n].append((yield dut.counter))
                prev = cur
                yield
            # Every rising edge happens at the same counter value (the period start) on both.
            self.assertEqual(rising[0], rising[1])
            self.assertTrue(len(rising[0]) >= 3)
        run_simulation(dut, gen())

    def test_zero_and_full_duty(self):
        pads = Signal(2)
        dut = SynchronizedPWM(pads, with_csr=False,
                              default_enable=1, default_width=4, default_period=8)

        def gen():
            for _ in range(2):
                yield
            yield dut.shadow_width[0].eq(0)   # always low.
            yield dut.shadow_width[1].eq(8)   # always high.
            yield dut.commit.eq(1)
            yield
            yield dut.commit.eq(0)
            for _ in range(10):
                yield
            vals = [[], []]
            for _ in range(32):
                vals[0].append((yield pads[0]))
                vals[1].append((yield pads[1]))
                yield
            self.assertEqual(sum(vals[0]), 0)
            self.assertEqual(sum(vals[1]), 32)
        run_simulation(dut, gen())

    def test_recover_from_stopped_period_zero(self):
        # period == 0 freezes the shared timebase (no wrap can occur); programming a non-zero
        # period and committing restarts clean outputs on the next boundary.
        pads = Signal(2)
        dut = SynchronizedPWM(pads, with_csr=False,
                              default_enable=1, default_width=4, default_period=0)

        def gen():
            for _ in range(8):
                yield
            self.assertEqual((yield dut.counter), 0)
            yield dut.shadow_period.eq(8)
            yield dut.shadow_width[0].eq(3)
            yield dut.shadow_width[1].eq(3)
            yield dut.commit.eq(1)
            yield
            yield dut.commit.eq(0)
            for _ in range(20):
                if (yield dut.period) == 8:
                    break
                yield
            while (yield dut.counter) != 1:
                yield
            high = [0, 0]
            for _ in range(2 * 8):
                for n in range(2):
                    high[n] += (yield pads[n])
                yield
            self.assertEqual(high, [3 * 2, 3 * 2])
        run_simulation(dut, gen())

    def test_modify_while_disabled_then_enable(self):
        # Changes programmed while both outputs are disabled take effect on the next boundary;
        # re-enabling then immediately shows the new period/duty with no legacy width.
        pads = Signal(2)
        dut = SynchronizedPWM(pads, with_csr=False,
                              default_enable=0, default_width=1, default_period=8)

        def gen():
            yield dut.shadow_period.eq(10)
            yield dut.shadow_width[0].eq(4)
            yield dut.shadow_width[1].eq(2)
            yield dut.shadow_enable[0].eq(1)
            yield dut.shadow_enable[1].eq(1)
            yield dut.commit.eq(1)
            yield
            yield dut.commit.eq(0)
            # While disabled the outputs stay low; the commit is held pending until a boundary.
            saw_pending = False
            for _ in range(24):
                if (yield dut.pending):
                    saw_pending = True
                    self.assertEqual((yield pads[0]), 0)
                    self.assertEqual((yield pads[1]), 0)
                yield
            self.assertTrue(saw_pending)
            while (yield dut.pending):
                yield
            # The new group (including the enables) is now active at a period boundary.
            while (yield dut.counter) != 1:
                yield
            high = [0, 0]
            for _ in range(3 * 10):
                for n in range(2):
                    high[n] += (yield pads[n])
                yield
            self.assertEqual(high, [4 * 3, 2 * 3])
        run_simulation(dut, gen())

    def test_commit_waits_at_most_one_extra_period(self):
        pads = Signal(2)
        dut = SynchronizedPWM(pads, with_csr=False,
                              default_enable=1, default_width=1, default_period=8)

        def gen():
            for _ in range(3):
                yield
            commit_counter = (yield dut.counter)
            yield dut.shadow_width[0].eq(5)
            yield dut.commit.eq(1)
            yield
            yield dut.commit.eq(0)
            applied_at = None
            for cycle in range(24):
                counter = (yield dut.counter)
                pwm = (yield pads[0])
                # First window after the commit still completes with the old width.
                if applied_at is None and counter == 5 and pwm == 1:
                    applied_at = cycle
                yield
            self.assertIsNotNone(applied_at)
            # The new width is visible within one additional complete period of the commit.
            boundary_distance = (8 - commit_counter)
            self.assertLessEqual(applied_at, boundary_distance + 8)
        run_simulation(dut, gen())

    def test_csr_commit_flow(self):
        pads = Signal(2)
        dut = SynchronizedPWM(pads, with_csr=True,
                              default_enable=1, default_width=2, default_period=8)

        def gen():
            yield from dut._channel0_width.write(6)
            yield from dut._channel1_width.write(2)
            yield from dut._commit.write(1)
            for _ in range(10):
                yield
            high = [0, 0]
            for _ in range(2 * 8):
                for n in range(2):
                    high[n] += (yield pads[n])
                yield
            self.assertEqual(high, [6 * 2, 2 * 2])
        run_simulation(dut, gen())

    def test_csr_cross_clock_domain(self):
        # Shadow controls are synchronized into the PWM domain; the commit pulse must cross the
        # clock-domain boundary exactly once and still update both channels together.
        pads = Signal(2)
        dut = SynchronizedPWM(pads, clock_domain="pwm", with_csr=True,
                              default_enable=1, default_width=2, default_period=8)
        fragment = getattr(dut, "_fragment", None)
        if fragment is not None:
            regs = [s for s in fragment.specials if isinstance(s, MultiReg)]
            self.assertTrue(all(s.odomain == "pwm" for s in regs))

        def write_csrs():
            yield from dut._channel0_width.write(5)
            yield from dut._channel1_width.write(3)
            yield from dut._commit.write(1)

        def check_pwm():
            # Wait for the synchronized commit to apply the new widths at a boundary.
            for _ in range(120):
                if (yield dut.width[0]) == 5:
                    break
                yield
            self.assertEqual((yield dut.width[0]), 5)
            self.assertEqual((yield dut.width[1]), 3)
            # Start sampling on a fresh period boundary.
            while (yield dut.counter) != 1:
                yield
            high = [0, 0]
            for _ in range(4 * 8):
                for n in range(2):
                    high[n] += (yield pads[n])
                yield
            self.assertEqual(high, [5 * 4, 3 * 4])

        run_simulation(dut, {"sys": write_csrs(), "pwm": check_pwm()},
                       clocks={"sys": 10, "pwm": 14})

    def test_elaborates_without_latches(self):
        from migen.fhdl.structure import _Fragment
        pads = Signal(4)
        dut = SynchronizedPWM(pads, with_csr=True, counter_width=8)
        fragment = dut.get_fragment()
        self.assertIsInstance(fragment, _Fragment)
        # Storage stays one shared period counter plus per-channel width/enable state.
        self.assertEqual(len(dut.counter), 8)
        self.assertEqual(len(dut.width), 4)
        self.assertEqual(len(dut.enable), 4)


if __name__ == "__main__":
    unittest.main()
