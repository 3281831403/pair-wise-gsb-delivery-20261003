#
# This file is part of LiteX.
#
# Copyright (c) 2026 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

import json
import os
import shutil
import subprocess
import tempfile
import unittest

from migen import *
from migen.genlib.cdc import MultiReg

from migen.fhdl import verilog

from litex.soc.cores.pwm import PWM, MultiChannelPWM, ComplementaryPWM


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


# Complementary PWM Test Helpers -------------------------------------------------------------------

def sample_complementary(dut, cycles, poke=None):
    """Sample a ComplementaryPWM for `cycles` clocks. poke(i) may return a list of statements
    applied before cycle i's edge. Returns one dict of sampled signals per cycle."""
    samples = []
    def gen():
        for i in range(cycles):
            if poke is not None:
                for stmt in poke(i):
                    yield stmt
            yield
            samples.append({
                "counter"  : (yield dut.counter),
                "enable"   : (yield dut.enable),
                "reset"    : (yield dut.reset),
                "width"    : (yield dut.active_width),
                "period"   : (yield dut.active_period),
                "dead_time": (yield dut.active_dead_time),
                "p"        : (yield dut.pwm_p),
                "n"        : (yield dut.pwm_n),
            })
    run_simulation(dut, gen())
    return samples


def check_complementary_samples(testcase, samples):
    # Both outputs must never be active after the same clock edge.
    testcase.assertTrue(all(not (s["p"] and s["n"]) for s in samples))
    # Cycle-accurate model: the outputs are registered functions of the previous cycle's
    # counter, enable/reset and active (post-boundary) configuration.
    for prev, cur in zip(samples, samples[1:]):
        run   = prev["enable"] and not prev["reset"]
        exp_p = run and (prev["dead_time"] <= prev["counter"] < prev["width"])
        exp_n = run and (prev["counter"] >= prev["width"] + prev["dead_time"])
        testcase.assertEqual((cur["p"], cur["n"]), (int(exp_p), int(exp_n)))


def split_periods(samples):
    """Split samples at period starts (counter wrapping to 0). Leading and trailing
    partial periods are dropped."""
    periods, current, prev = [], None, None
    for s in samples:
        if s["counter"] == 0 and (prev is None or prev["counter"] != 0):
            if current:
                periods.append(current)
            current = []
        if current is not None:
            current.append(s)
        prev = s
    return periods


def steady_periods(samples):
    """Periods whose active configuration matches the previous period's, i.e. periods
    fully covered by one configuration with no in-flight update at their boundary."""
    periods = split_periods(samples)
    key = lambda p: (p[0]["width"], p[0]["period"], p[0]["dead_time"])
    return [cur for prev, cur in zip(periods, periods[1:]) if key(prev) == key(cur)]


class TestComplementaryPWM(unittest.TestCase):
    def make_dut(self, **kwargs):
        kwargs.setdefault("with_csr", False)
        kwargs.setdefault("counter_width", 8)
        return ComplementaryPWM(**kwargs)

    def test_default_dead_time_validation(self):
        with self.assertRaisesRegex(ValueError, "dead-time"):
            ComplementaryPWM(counter_width=8, default_dead_time=256)
        with self.assertRaisesRegex(ValueError, "dead-time"):
            ComplementaryPWM(counter_width=8, default_dead_time=-1)

    def test_never_both_active_config_sweep(self):
        # Sweep (width, period, dead_time) configurations, switching at arbitrary cycles:
        # after every clock edge the outputs must never be active together and must match
        # the cycle-accurate model (which embeds the dead-time behavior).
        dut = self.make_dut()
        configs = [(4, 16, 2), (1, 8, 0), (3, 16, 2), (15, 16, 1), (8, 16, 0), (2, 16, 6), (0, 16, 2)]
        def poke(i):
            stmts = []
            if i == 1:
                stmts.append(dut.enable.eq(1))  # after the parked boundary load
            if i % 40 == 0:
                width, period, dead_time = configs[(i//40) % len(configs)]
                stmts += [dut.width.eq(width), dut.period.eq(period), dut.dead_time.eq(dead_time)]
            return stmts
        samples = sample_complementary(dut, 40*len(configs) + 40, poke)
        check_complementary_samples(self, samples)

    def test_dead_time_gap_duration(self):
        # width=6, period=16, dead_time=3: both outputs low for exactly 3 cycles around
        # each transition, measured on the pins.
        dut = self.make_dut()
        def poke(i):
            if i == 0:
                return [dut.width.eq(6), dut.period.eq(16), dut.dead_time.eq(3)]
            if i == 1:
                return [dut.enable.eq(1)]
            return []
        samples = sample_complementary(dut, 4 + 3*16 + 8, poke)
        check_complementary_samples(self, samples)
        p = [s["p"] for s in samples]
        n = [s["n"] for s in samples]
        transitions = 0
        for i in range(1, len(samples) - 3):
            if (p[i-1] and not p[i]) or (n[i-1] and not n[i]):
                transitions += 1
                self.assertTrue(all(not p[i+k] and not n[i+k] for k in range(3)))
                self.assertEqual(p[i+3] | n[i+3], 1)
        self.assertGreaterEqual(transitions, 4)

    def test_single_active_cycle(self):
        # Duty with a single active cycle per period, with and without dead-time.
        for width, dead_time in [(1, 0), (3, 2)]:
            with self.subTest(width=width, dead_time=dead_time):
                dut = self.make_dut()
                def poke(i):
                    if i == 0:
                        return [dut.width.eq(width), dut.period.eq(16),
                                dut.dead_time.eq(dead_time)]
                    if i == 1:
                        return [dut.enable.eq(1)]
                    return []
                samples = sample_complementary(dut, 4 + 5*16, poke)
                check_complementary_samples(self, samples)
                periods = steady_periods(samples)
                self.assertGreaterEqual(len(periods), 3)
                for period_samples in periods:
                    self.assertEqual(sum(s["p"] for s in period_samples), 1)

    def test_near_full_duty(self):
        # width=15, dead_time=1: pwm_p active 14 cycles per period; the 1-cycle pwm_n
        # segment is shorter than the dead-time and is suppressed. width=16, dead_time=0:
        # pwm_p always active.
        dut = self.make_dut()
        def poke(i):
            if i == 0:  return [dut.width.eq(15), dut.period.eq(16), dut.dead_time.eq(1)]
            if i == 1:  return [dut.enable.eq(1)]
            if i == 40: return [dut.width.eq(16), dut.dead_time.eq(0)]
            return []
        samples = sample_complementary(dut, 40 + 4*16, poke)
        check_complementary_samples(self, samples)
        for period_samples in steady_periods(samples):
            active = period_samples[0]
            p_count = sum(s["p"] for s in period_samples)
            n_count = sum(s["n"] for s in period_samples)
            if active["width"] == 15:
                self.assertEqual((p_count, n_count), (14, 0))
            elif active["width"] == 16:
                self.assertEqual((p_count, n_count), (16, 0))

    def test_update_takes_effect_at_period_boundary(self):
        # A pending update requested mid-period becomes active exactly at the next period
        # start (counter == 0), and the new duty is visible from that period on.
        dut = self.make_dut()
        def poke(i):
            if i == 0:  return [dut.width.eq(8), dut.period.eq(16), dut.dead_time.eq(2)]
            if i == 1:  return [dut.enable.eq(1)]
            if i == 21: return [dut.width.eq(4), dut.dead_time.eq(3)]  # mid-period request
            return []
        samples = sample_complementary(dut, 4*16 + 8, poke)
        check_complementary_samples(self, samples)
        # Switches of the active configuration after the request (the initial parked load
        # at cycle 1 is not an update).
        switches = [i for i in range(22, len(samples))
                    if (samples[i]["width"], samples[i]["dead_time"]) !=
                       (samples[i-1]["width"], samples[i-1]["dead_time"])]
        self.assertEqual(len(switches), 1)
        self.assertEqual(samples[switches[0]]["counter"], 0)  # effective from a period start
        self.assertEqual((samples[switches[0]]["width"], samples[switches[0]]["dead_time"]), (4, 3))
        self.assertGreater(switches[0], 21)                   # not before the request
        # Steady-state duty before/after: 8-2=6 and 4-3=1 active cycles per period.
        periods = split_periods(samples)
        before  = [p for p in periods if (p[0]["width"], p[0]["dead_time"]) == (8, 2)]
        after   = [p for p in steady_periods(samples) if (p[0]["width"], p[0]["dead_time"]) == (4, 3)]
        self.assertGreaterEqual(len(before), 1)
        self.assertGreaterEqual(len(after), 1)
        self.assertTrue(all(sum(s["p"] for s in p) == 6 for p in before))
        self.assertTrue(all(sum(s["p"] for s in p) == 1 for p in after))

    def test_multiple_updates_within_period(self):
        # Several requests during one period: only the final values apply, all at the
        # same period boundary.
        dut = self.make_dut()
        def poke(i):
            if i == 0:  return [dut.width.eq(8), dut.period.eq(16), dut.dead_time.eq(2)]
            if i == 1:  return [dut.enable.eq(1)]
            if i == 20: return [dut.width.eq(2)]
            if i == 23: return [dut.width.eq(6)]
            if i == 27: return [dut.dead_time.eq(1)]
            return []
        samples = sample_complementary(dut, 5*16, poke)
        check_complementary_samples(self, samples)
        switches = [i for i in range(28, len(samples))
                    if (samples[i]["width"], samples[i]["dead_time"]) !=
                       (samples[i-1]["width"], samples[i-1]["dead_time"])]
        self.assertEqual(len(switches), 1)  # a single atomic update
        self.assertEqual(samples[switches[0]]["counter"], 0)
        self.assertEqual((samples[switches[0]]["width"], samples[switches[0]]["dead_time"]), (6, 1))
        # The intermediate width=2 request must never become active.
        self.assertFalse(any(s["width"] == 2 for s in samples))

    def test_reset_during_transition(self):
        # Reset landing in the pwm_p -> pwm_n dead-time interval: both outputs go low
        # immediately, the counter is held at 0, and the configuration is preserved.
        dut = self.make_dut()
        def poke(i):
            if i == 0:  return [dut.width.eq(8), dut.period.eq(16), dut.dead_time.eq(2)]
            if i == 1:  return [dut.enable.eq(1)]
            if i == 26: return [dut.reset.eq(1)]  # counter == 9: inside the [8, 10) gap
            if i == 30: return [dut.reset.eq(0)]
            return []
        samples = sample_complementary(dut, 4*16, poke)
        check_complementary_samples(self, samples)
        # The reset request lands in the both-low transition interval.
        self.assertEqual((samples[26]["counter"], samples[26]["p"], samples[26]["n"]), (9, 0, 0))
        # While reset is asserted both outputs are low and the counter is held at 0.
        for s in samples[27:31]:
            self.assertEqual((s["p"], s["n"], s["counter"]), (0, 0, 0))
        # After release the counter restarts from 0 with the same active configuration.
        self.assertEqual(samples[31]["counter"], 1)
        self.assertEqual((samples[31]["width"], samples[31]["period"], samples[31]["dead_time"]),
                         (8, 16, 2))
        for period_samples in steady_periods(samples[31:]):
            self.assertEqual(sum(s["p"] for s in period_samples), 6)

    def test_suppression_and_recovery(self):
        # dead_time longer than the active high segment: pwm_p is suppressed for the whole
        # period; a later configuration with enough room restores it at the next boundary.
        dut = self.make_dut()
        def poke(i):
            if i == 0:  return [dut.width.eq(4), dut.period.eq(16), dut.dead_time.eq(6)]
            if i == 1:  return [dut.enable.eq(1)]
            if i == 40: return [dut.width.eq(12)]
            return []
        samples = sample_complementary(dut, 40 + 3*16, poke)
        check_complementary_samples(self, samples)
        suppressed = [p for p in split_periods(samples) if p[0]["width"] == 4]
        self.assertGreaterEqual(len(suppressed), 2)
        for period_samples in suppressed:
            self.assertEqual(sum(s["p"] for s in period_samples), 0)          # suppressed
            self.assertEqual(sum(s["n"] for s in period_samples), 16 - 4 - 6) # pwm_n switches
        recovered = [p for p in steady_periods(samples) if p[0]["width"] == 12]
        self.assertGreaterEqual(len(recovered), 1)
        for period_samples in recovered:
            self.assertEqual(sum(s["p"] for s in period_samples), 12 - 6)

    def test_two_instances_independent(self):
        # Two instances with different configurations run in parallel: each applies its
        # update on its own period boundary, neither delays the other.
        class Dual(Module):
            def __init__(self):
                self.submodules.a = ComplementaryPWM(with_csr=False, counter_width=8)
                self.submodules.b = ComplementaryPWM(with_csr=False, counter_width=8)
        dut = Dual()
        samples = {"a": [], "b": []}
        def gen():
            for i in range(6*12):
                if i == 0:
                    yield dut.a.width.eq(4)
                    yield dut.a.period.eq(8)
                    yield dut.a.dead_time.eq(1)
                    yield dut.b.width.eq(6)
                    yield dut.b.period.eq(12)
                    yield dut.b.dead_time.eq(2)
                if i == 1:
                    yield dut.a.enable.eq(1)
                    yield dut.b.enable.eq(1)
                if i == 13:  # mid-period for both instances
                    yield dut.a.width.eq(6)
                    yield dut.b.width.eq(3)
                yield
                for name, inst in [("a", dut.a), ("b", dut.b)]:
                    samples[name].append({
                        "counter"  : (yield inst.counter),
                        "enable"   : (yield inst.enable),
                        "reset"    : (yield inst.reset),
                        "width"    : (yield inst.active_width),
                        "period"   : (yield inst.active_period),
                        "dead_time": (yield inst.active_dead_time),
                        "p"        : (yield inst.pwm_p),
                        "n"        : (yield inst.pwm_n),
                    })
        run_simulation(dut, gen())
        check_complementary_samples(self, samples["a"])
        check_complementary_samples(self, samples["b"])
        switches = {}
        for name in ["a", "b"]:
            switches[name] = [i for i in range(14, len(samples[name]))
                              if samples[name][i]["width"] != samples[name][i-1]["width"]]
        # Periods 8 and 12, request at cycle 13: each follows its own period boundary.
        self.assertEqual(switches["a"], [17])
        self.assertEqual(switches["b"], [25])
        self.assertEqual(samples["a"][17]["width"], 6)
        self.assertEqual(samples["b"][25]["width"], 3)
        # Steady-state duties after the update: 6-1=5 and 3-2=1 active cycles per period.
        for name, expect in [("a", 5), ("b", 1)]:
            for period_samples in steady_periods(samples[name]):
                if period_samples[0]["width"] == (6 if name == "a" else 3):
                    self.assertEqual(sum(s["p"] for s in period_samples), expect)

    def test_free_run_keeps_period(self):
        # No updates: the requested period is maintained indefinitely.
        dut = self.make_dut()
        def poke(i):
            if i == 0:
                return [dut.width.eq(4), dut.period.eq(10), dut.dead_time.eq(1)]
            if i == 1:
                return [dut.enable.eq(1)]
            return []
        samples = sample_complementary(dut, 8*10 + 5, poke)
        check_complementary_samples(self, samples)
        rises = [i for i in range(1, len(samples)) if samples[i]["p"] and not samples[i-1]["p"]]
        self.assertGreaterEqual(len(rises), 6)
        self.assertTrue(all(b - a == 10 for a, b in zip(rises, rises[1:])))

    def test_csr_synchronizer_destination(self):
        for clock_domain in ["sys", "pwm"]:
            with self.subTest(clock_domain=clock_domain):
                dut = ComplementaryPWM(clock_domain=clock_domain)
                regs = [s for s in dut.get_fragment().specials if isinstance(s, MultiReg)]
                self.assertEqual(len(regs), 4)
                self.assertTrue(all(s.odomain == clock_domain for s in regs))
                self.assertTrue(all(s.n == (0 if clock_domain == "sys" else 2) for s in regs))

    def test_default_dead_time_validation(self):
        with self.assertRaisesRegex(ValueError, "dead-time"):
            ComplementaryPWM(counter_width=8, default_dead_time=256)
        with self.assertRaisesRegex(ValueError, "dead-time"):
            ComplementaryPWM(counter_width=8, default_dead_time=-1)

    def test_csr(self):
        # Duty/dead-time driven through the CSR interface.
        dut = ComplementaryPWM(counter_width=8)
        samples = []
        def gen():
            yield from dut._width.write(6)
            yield from dut._period.write(16)
            yield from dut._dead_time.write(2)
            yield from dut._enable.write(1)
            for _ in range(4*16):
                yield
                samples.append({
                    "counter"  : (yield dut.counter),
                    "enable"   : (yield dut.enable),
                    "reset"    : (yield dut.reset),
                    "width"    : (yield dut.active_width),
                    "period"   : (yield dut.active_period),
                    "dead_time": (yield dut.active_dead_time),
                    "p"        : (yield dut.pwm_p),
                    "n"        : (yield dut.pwm_n),
                })
        run_simulation(dut, gen())
        check_complementary_samples(self, samples)
        periods = steady_periods(samples)
        self.assertGreaterEqual(len(periods), 2)
        for period_samples in periods:
            self.assertEqual(sum(s["p"] for s in period_samples), 6 - 2)


# Verilog testbench for the exported ComplementaryPWM: checks on the actual pins that the
# outputs are never active together, that each transition is surrounded by a both-low gap
# of exactly dead_time cycles, that a dead_time longer than the active segment suppresses
# the pulse, and that a later configuration recovers it.
COMPLEMENTARY_PWM_TB = r"""
`timescale 1ns/1ps
module tb;
    reg        sys_clk   = 0;
    reg        sys_rst   = 1;
    reg        enable    = 0;
    reg        reset     = 0;
    reg  [7:0] width     = 0;
    reg  [7:0] period    = 0;
    reg  [7:0] dead_time = 0;
    wire       pwm_p;
    wire       pwm_n;
    wire [7:0] counter;

    integer cycle      = 0;
    integer errors     = 0;
    integer dt_current = 0;
    integer p_fall     = -1;
    integer n_fall     = -1;
    reg     checking   = 0;
    reg     prev_p     = 0;
    reg     prev_n     = 0;

    complementary_pwm dut (
        .sys_clk  (sys_clk),
        .sys_rst  (sys_rst),
        .enable   (enable),
        .reset    (reset),
        .width    (width),
        .period   (period),
        .dead_time(dead_time),
        .pwm_p    (pwm_p),
        .pwm_n    (pwm_n),
        .counter  (counter)
    );

    always #5 sys_clk = ~sys_clk;

    always @(posedge sys_clk) cycle = cycle + 1;

    // After every clock edge the pins must never be active together, and each transition
    // must be surrounded by a both-low gap of exactly dt_current cycles.
    always @(negedge sys_clk) begin
        if (pwm_p && pwm_n) begin
            $display("FAIL: pwm_p and pwm_n both active at cycle %0d", cycle);
            errors = errors + 1;
        end
        if (checking) begin
            if (prev_p && !pwm_p) p_fall = cycle;
            if (prev_n && !pwm_n) n_fall = cycle;
            if (!prev_p && pwm_p && (n_fall >= 0) && ((cycle - n_fall) != dt_current)) begin
                $display("FAIL: n->p gap %0d != %0d at cycle %0d", cycle - n_fall, dt_current, cycle);
                errors = errors + 1;
            end
            if (!prev_n && pwm_n && (p_fall >= 0) && ((cycle - p_fall) != dt_current)) begin
                $display("FAIL: p->n gap %0d != %0d at cycle %0d", cycle - p_fall, dt_current, cycle);
                errors = errors + 1;
            end
        end
        prev_p = pwm_p;
        prev_n = pwm_n;
    end

    task wait_cycles(input integer n);
        integer k;
        begin
            for (k = 0; k < n; k = k + 1) @(posedge sys_clk);
        end
    endtask

    initial begin
        wait_cycles(3);
        sys_rst = 0;

        // Phase A: width=8, period=16, dead_time=2 -> gaps of 2 cycles on the pins.
        period = 16; width = 8; dead_time = 2;
        wait_cycles(1);
        enable = 1;
        wait_cycles(20);  // cross a period boundary
        p_fall = -1; n_fall = -1; dt_current = 2; checking = 1;
        wait_cycles(48);  // 3 full periods of checks
        checking = 0;

        // Phase B: dead_time longer than the active segment -> pwm_p suppressed, and the
        // suppression is visible on the pin for a whole period.
        width = 4; dead_time = 6;
        wait_cycles(20);  // cross a period boundary
        begin : phase_b
            integer k;
            integer n_rises;
            reg last_n;
            n_rises = 0;
            last_n = pwm_n;
            for (k = 0; k < 16; k = k + 1) begin
                @(negedge sys_clk);
                if (pwm_p) begin
                    $display("FAIL: pwm_p not suppressed at cycle %0d", cycle);
                    errors = errors + 1;
                end
                if (!last_n && pwm_n) n_rises = n_rises + 1;
                last_n = pwm_n;
            end
            if (n_rises != 1) begin
                $display("FAIL: pwm_n rose %0d times during suppression (expected 1)", n_rises);
                errors = errors + 1;
            end
        end

        // Phase C: back to a normal setting -> pwm_p recovers from the next period on.
        width = 12; dead_time = 2;
        wait_cycles(20);  // cross a period boundary
        p_fall = -1; n_fall = -1; dt_current = 2; checking = 1;
        begin : phase_c
            integer k;
            integer p_rises;
            reg last_p;
            p_rises = 0;
            last_p = pwm_p;
            for (k = 0; k < 32; k = k + 1) begin
                @(negedge sys_clk);
                if (!last_p && pwm_p) p_rises = p_rises + 1;
                last_p = pwm_p;
            end
            if (p_rises != 2) begin
                $display("FAIL: pwm_p rose %0d times after recovery (expected 2)", p_rises);
                errors = errors + 1;
            end
        end
        checking = 0;

        if (errors == 0) $display("TEST PASSED");
        else             $display("TEST FAILED: %0d error(s)", errors);
        $finish;
    end
endmodule
"""


class TestComplementaryPWMVerilog(unittest.TestCase):
    """Checks on the exported Verilog: pin behavior in a Verilog simulator and synthesis
    hygiene (no latches, exactly one period counter per instance)."""

    def setUp(self):
        self.tmp = self.make_workdir()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    @staticmethod
    def make_workdir():
        # Some sandboxes map mkdtemp's 0o700 mode to a non-writable directory; probe and
        # fall back to a plain directory under the current working directory.
        path = tempfile.mkdtemp(prefix="litex_pwm_test_")
        try:
            with open(os.path.join(path, ".probe"), "w"):
                pass
            return path
        except OSError:
            shutil.rmtree(path, ignore_errors=True)
            path = os.path.join(os.getcwd(), f"litex_pwm_test_{os.getpid()}")
            os.makedirs(path, exist_ok=True)
            return path

    def export_verilog(self, dut, ios, name):
        path = os.path.join(self.tmp, name + ".v")
        with open(path, "w") as f:
            f.write(verilog.convert(dut, ios=ios, name=name).main_source)
        return path

    def make_dut(self):
        return ComplementaryPWM(with_csr=False, counter_width=8)

    def dut_ios(self, dut):
        return {dut.pwm_p, dut.pwm_n, dut.enable, dut.reset,
                dut.width, dut.period, dut.dead_time, dut.counter}

    def test_exported_verilog_pins(self):
        iverilog = shutil.which("iverilog")
        vvp      = shutil.which("vvp")
        if iverilog is None or vvp is None:
            self.skipTest("iverilog/vvp not available")
        dut  = self.make_dut()
        dut_v = self.export_verilog(dut, self.dut_ios(dut), "complementary_pwm")
        tb_v  = os.path.join(self.tmp, "tb.v")
        with open(tb_v, "w") as f:
            f.write(COMPLEMENTARY_PWM_TB)
        sim_vvp = os.path.join(self.tmp, "sim.vvp")
        subprocess.run([iverilog, "-g2012", "-o", sim_vvp, dut_v, tb_v], check=True)
        r = subprocess.run([vvp, sim_vvp], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("FAIL", r.stdout)
        self.assertIn("TEST PASSED", r.stdout)

    def test_synthesis_no_latches_single_counter(self):
        yosys = shutil.which("yosys")
        if yosys is None:
            self.skipTest("yosys not available")

        # Two instances with independent configurations in one design.
        class Dual(Module):
            def __init__(self):
                self.submodules.a = ComplementaryPWM(with_csr=False, counter_width=8)
                self.submodules.b = ComplementaryPWM(with_csr=False, counter_width=8)
        dual = Dual()
        ios  = self.dut_ios(dual.a) | self.dut_ios(dual.b)
        for name, dut, top, counters in [
            ("single", self.make_dut(), "complementary_pwm", ["counter"]),
            ("dual",   dual,            "dual_pwm",          ["counter", "counter_1"]),
        ]:
            with self.subTest(top=top):
                dut_v = self.export_verilog(dut, ios if top == "dual_pwm" else self.dut_ios(dut),
                                            top if top == "dual_pwm" else "complementary_pwm")
                json_path = os.path.join(self.tmp, name + ".json")
                r = subprocess.run([
                    yosys, "-q", "-p",
                    f"read_verilog {dut_v}; hierarchy -top {top}; proc; opt; check -assert; "
                    f"write_json {json_path}",
                ], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertNotIn("latch", (r.stdout + r.stderr).lower())
                with open(json_path) as f:
                    netlist = json.load(f)
                module = netlist["modules"][top]
                # No latch cells.
                for cell in module["cells"].values():
                    self.assertNotIn("LATCH", cell["type"].upper())
                # Exactly one 8-bit period counter per instance, no duplicated set.
                found = sorted(n for n in module["netnames"] if "counter" in n)
                self.assertEqual(found, counters)
                for n in found:
                    self.assertEqual(len(module["netnames"][n]["bits"]), 8)


if __name__ == "__main__":
    unittest.main()
