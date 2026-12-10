#
# This file is part of LiteX.
#
# Copyright (c) 2015-2019 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

from migen import *
from migen.genlib.cdc import MultiReg, PulseSynchronizer

from litex.gen import *

from litex.soc.interconnect.csr import *

# Pulse Width Modulation ---------------------------------------------------------------------------

def _validate_counter_width(counter_width, default_width, default_period):
    if not isinstance(counter_width, int) or isinstance(counter_width, bool) or not 1 <= counter_width <= 32:
        raise ValueError("PWM counter_width must be an integer from 1 to 32.")
    if not 0 <= default_width < 2**counter_width or not 0 <= default_period < 2**counter_width:
        raise ValueError("PWM default width and period must fit counter_width.")


class PWM(LiteXModule):
    """Pulse Width Modulation

    Provides the minimal hardware to do Pulse Width Modulation.

    Pulse Width Modulation can be useful for various purposes: dim leds, regulate a fan, control
    an oscillator. Software can configure the PWM width and period and enable/disable it.

    ``counter_width`` optionally reduces the counter, comparators and width/period CSRs for
    applications that do not need 32-bit resolution. The default register layout is unchanged.
    Width/period updates are not atomic; disable the output and allow controls to settle when
    reconfiguring a PWM in a different clock domain.
    """
    def __init__(self, pwm=None, clock_domain="sys", counter=None, with_csr=True,
        default_enable = 0,
        default_width  = 0,
        default_period = 0,
        counter_enable = None,
        counter_width  = 32):
        _validate_counter_width(counter_width, default_width, default_period)
        if pwm is None:
            self.pwm = pwm = Signal()
        self.reset  = Signal()
        self.enable = Signal(reset=default_enable)
        self.width  = Signal(counter_width, reset=default_width)
        self.period = Signal(counter_width, reset=default_period)

        # # #

        sync = getattr(self.sync, clock_domain)

        # PWM Counter/Period logic.
        if counter is None:
            # A shared timebase can run while this channel's output is disabled.
            if counter_enable is None:
                counter_enable = self.enable
            self.counter = counter = Signal(counter_width, reset_less=True)
            sync += [
                counter.eq(0),
                If(counter_enable & ~self.reset,
                    If(counter < (self.period - 1),
                        counter.eq(counter + 1)
                    )
                )
            ]

        # PWM Width logic.
        sync += pwm.eq(self.enable & (counter < self.width))

        if with_csr:
            self.add_csr(clock_domain)

    def add_enable_width_csr(self, clock_domain):
        self._enable = CSRStorage(description="""PWM Enable.\n
            Write ``1`` to enable PWM.""",
            reset = self.enable.reset)
        self._width  = CSRStorage(len(self.width), reset_less=True, description="""PWM Width.\n
            Defines the *Duty cycle* of the PWM. PWM is active high for *Width* ``{cd}_clk`` cycles and
            active low for *Period - Width* ``{cd}_clk`` cycles.""".format(cd=clock_domain),
            reset = self.width.reset)

        n = 0 if clock_domain == "sys" else 2
        self.specials += [
            MultiReg(self._enable.storage, self.enable, odomain=clock_domain, n=n),
            MultiReg(self._width.storage,  self.width,  odomain=clock_domain, n=n),
        ]

    def add_period_csr(self, clock_domain):
        self._period = CSRStorage(len(self.period), reset_less=True, description="""PWM Period.\n
            Defines the *Period* of the PWM in ``{cd}_clk`` cycles.""".format(cd=clock_domain),
            reset = self.period.reset)

        n = 0 if clock_domain == "sys" else 2
        self.specials += MultiReg(self._period.storage, self.period, odomain=clock_domain, n=n)

    def add_csr(self, clock_domain):
        self.add_enable_width_csr(clock_domain)
        self.add_period_csr(clock_domain)

# Multi Channel Pulse Width Modulation -------------------------------------------------------------

class MultiChannelPWM(LiteXModule):
    """Multi-Channel Pulse Width Modulation

    PWM module with Multi-Channel support.

    Channel 0 supplies the shared period. The timebase runs while any channel is enabled;
    disabling an individual channel only disables its output.
    """
    def __init__(self, pads, clock_domain="sys",
        default_enable = 0,
        default_width  = 0,
        default_period = 0,
        counter_width  = 32):
        _validate_counter_width(counter_width, default_width, default_period)

        # # #

        nchannels = len(pads)

        counter = Signal(counter_width, reset_less=True)
        counter_enable = Signal()
        enables = []
        for n in range(nchannels):
            pwm = PWM(
                pwm            = pads[n],
                clock_domain   = clock_domain,
                with_csr       = False,
                counter        = None if n == 0 else counter,
                default_enable = default_enable,
                default_width  = default_width,
                default_period = default_period,
                counter_enable = counter_enable,
                counter_width  = counter_width,
            )

            if n == 0:
                self.comb += counter.eq(pwm.counter)
                pwm.add_period_csr(clock_domain)
            pwm.add_enable_width_csr(clock_domain)
            self.add_module(name=f"channel{n}", module=pwm)
            enables.append(pwm.enable)
        self.comb += counter_enable.eq(Reduce("OR", enables))

# Synchronized Pulse Width Modulation --------------------------------------------------------------

class SynchronizedPWM(LiteXModule):
    """Synchronized multi-channel Pulse Width Modulation.

    Two PWM channels (e.g. illumination and a camera marker) share a single timebase so their
    edges keep a common phase. Software writes new period/width/enable values into shadow
    registers; the values only become active together, at the next common period boundary, after
    the ``commit`` control is pulsed. Reconfiguring therefore never truncates the period or the
    high pulse currently being generated, and writing only one channel leaves the other
    channel's active behaviour untouched until the boundary.

    ``period == 0`` freezes the shared timebase (no wrap occurs); programming a non-zero period
    and committing restarts the outputs. Storage is one shared period counter plus, per channel,
    active and shadow width/enable registers, all built from synchronous (edge-triggered)
    storage.
    """
    def __init__(self, pads, clock_domain="sys",
        default_enable = 0,
        default_width  = 0,
        default_period = 0,
        counter_width  = 32,
        with_csr       = True):
        _validate_counter_width(counter_width, default_width, default_period)

        # # #

        nchannels = len(pads)
        sync = getattr(self.sync, clock_domain)
        self.counter_width = counter_width

        # Software-facing shadow configuration, written at any time.
        self.shadow_period = Signal(counter_width, reset=default_period)
        self.shadow_width  = Array(Signal(counter_width, reset=default_width)
                                   for _ in range(nchannels))
        self.shadow_enable = Array(Signal(reset=default_enable)
                                   for _ in range(nchannels))

        # Active configuration driving the current, complete period.
        self.period = Signal(counter_width, reset=default_period, reset_less=True)
        self.width  = Array(Signal(counter_width, reset=default_width, reset_less=True)
                            for _ in range(nchannels))
        self.enable = Array(Signal(reset=default_enable, reset_less=True)
                            for _ in range(nchannels))

        # Shared timebase.
        self.counter = Signal(counter_width, reset_less=True)

        # Pending shadow -> active transfer, applied at the next common period boundary.
        self.pending = Signal(reset_less=True)
        self.commit  = Signal()

        # # #

        wrap = (self.counter >= (self.period - 1))
        sync += [
            If(wrap,
                # Boundary: apply the pending configuration together, then restart the timebase.
                If(self.pending,
                    self.period.eq(self.shadow_period),
                    [self.width[n].eq(self.shadow_width[n]) for n in range(nchannels)],
                    [self.enable[n].eq(self.shadow_enable[n]) for n in range(nchannels)],
                    self.pending.eq(0),
                ),
                self.counter.eq(0),
            ).Else(
                self.counter.eq(self.counter + 1),
            ),
            # A commit is held until the boundary, so a change made mid-period waits at most one
            # extra complete period before becoming visible.
            If(self.commit, self.pending.eq(1)),
        ]

        for n in range(nchannels):
            pwm = Signal()
            sync += pwm.eq(self.enable[n] & (self.counter < self.width[n]))
            self.comb += pads[n].eq(pwm)

        if with_csr:
            self.add_csr(clock_domain)

    def add_csr(self, clock_domain):
        n = 0 if clock_domain == "sys" else 2

        def drive(target, source):
            if clock_domain == "sys":
                self.comb += target.eq(source)
            else:
                self.specials += MultiReg(source, target, odomain=clock_domain, n=n)

        self._period = CSRStorage(len(self.shadow_period), reset_less=True,
            description="Shadow PWM period in ``{cd}_clk`` cycles, applied at the next boundary."
                .format(cd=clock_domain),
            reset=self.shadow_period.reset)
        drive(self.shadow_period, self._period.storage)

        for channel in range(len(self.shadow_width)):
            width_csr = CSRStorage(self.counter_width, reset_less=True,
                description="Channel {} shadow width (duty cycle), applied at the next boundary."
                    .format(channel),
                reset=self.shadow_width[channel].reset)
            enable_csr = CSRStorage(1,
                description="Channel {} shadow enable, applied at the next boundary."
                    .format(channel),
                reset=self.shadow_enable[channel].reset)
            setattr(self, f"_channel{channel}_width", width_csr)
            setattr(self, f"_channel{channel}_enable", enable_csr)
            drive(self.shadow_width[channel], width_csr.storage)
            drive(self.shadow_enable[channel], enable_csr.storage)

        self._commit = CSRStorage(1, description="""Commit the shadow configuration.\n
            Writing ``1`` latches the current period and per-channel width/enable shadows so they
            take effect together at the next common period boundary.""")
        if clock_domain == "sys":
            self.comb += self.commit.eq(self._commit.re)
        else:
            commit_sync = PulseSynchronizer("sys", clock_domain)
            self.submodules += commit_sync
            self.comb += [
                commit_sync.i.eq(self._commit.re),
                self.commit.eq(commit_sync.o),
            ]
