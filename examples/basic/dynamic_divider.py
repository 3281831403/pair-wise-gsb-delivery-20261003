from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.wiring import In, Out
from amaranth.cli import main


__all__ = ["GlitchlessDivider"]


class GlitchlessDivider(wiring.Component):
    """Runtime-reconfigurable, glitch-free integer clock divider.

    The divider consumes a single ``sync`` input clock and emits a 50% duty-cycle
    style waveform on :attr:`o` whose period is ``ratio`` input clock beats:

    * an even ``ratio`` yields two equal phases of ``ratio // 2`` beats;
    * an odd ``ratio`` yields adjacent phases of ``ratio // 2`` and
      ``ratio // 2 + 1`` beats (the low phase is one beat longer), so every
      pulse, high or low, is at least one whole input clock beat wide.

    A new ratio is only latched at the boundary between two complete output
    periods.  The output is a registered signal driven exclusively from the
    ``sync`` domain, so changing the ratio can never truncate the phase that is
    currently in progress and cannot produce a runt pulse or a combinational
    glitch.

    The configuration interface follows a simple valid/ready handshake:

    * :attr:`ratio_valid` is accepted only while :attr:`ratio_ready` is high,
      i.e. when no request is already waiting for the next period boundary;
    * :attr:`applied` pulses for exactly one ``sync`` beat when a latched
      request becomes the active ratio, giving an observable "take effect"
      event distinct from the "accepted" handshake;
    * :attr:`error` pulses (and the request is refused through a low
      :attr:`ratio_ready`) whenever the requested ratio is smaller than
      ``MIN_RATIO``;
    * :attr:`active_ratio` and :attr:`pending` expose the currently effective
      and queued-up ratios so a slow sampling front-end can observe the state.

    Parameters
    ----------
    width : int
        Bit width of every ratio-carrying signal.  Ratios from ``MIN_RATIO``
        to ``2 ** width - 1`` are accepted.
    default_ratio : int
        Ratio made active immediately when reset is released.  It is retained
        until the first valid reconfiguration takes effect.
    """

    #: Smallest legal divisor.  A ratio of 1 would make the output equal the
    #: input clock and leave no room for distinct high/low phases.
    MIN_RATIO = 2

    def __init__(self, width=4, default_ratio=4):
        if width < 1:
            raise ValueError(f"width must be positive, got {width!r}")
        if not (self.MIN_RATIO <= default_ratio < 2 ** width):
            raise ValueError(
                f"default_ratio {default_ratio!r} must lie in "
                f"[{self.MIN_RATIO}, {2 ** width - 1}]")
        super().__init__({
            # configuration port (valid/ready handshake)
            "ratio":        In(width),
            "ratio_valid":  In(1),
            "ratio_ready":  Out(1),
            "error":        Out(1),
            # observability port
            "active_ratio": Out(width),
            "pending":      Out(1),
            "applied":      Out(1),
            # divided clock output
            "o":            Out(1),
        })
        self.width         = width
        self.default_ratio = default_ratio

    def elaborate(self, platform):
        m = Module()

        ratio       = self.ratio
        ratio_valid = self.ratio_valid
        legal       = ratio >= self.MIN_RATIO

        # Ratio currently generating the waveform.  It is only ever updated at a
        # period boundary, which keeps the in-progress period intact.
        active = Signal(self.width, init=self.default_ratio)
        # One pending request waits for the next period boundary.
        queued       = Signal(self.width)
        has_queued   = Signal()

        phase       = Signal(self.width)
        output      = Signal(init=1)
        applied_reg = Signal()
        # Exposed for testbench/waveform observation only.
        self._phase      = phase
        self._active     = active
        self._queued     = queued
        self._has_queued = has_queued

        high_beats = active // 2

        boundary = phase == (active - 1)

        # A request can be taken when the slot is empty, or on the beat the
        # pending slot drains at a period boundary.  Illegal ratios are refused.
        accept = ratio_valid & legal & (~has_queued | boundary)
        m.d.comb += [
            self.ratio_ready.eq(accept),
            self.error.eq(ratio_valid & ~legal),
            self.active_ratio.eq(active),
            self.pending.eq(has_queued),
            self.applied.eq(applied_reg),
            self.o.eq(output),
        ]

        with m.If(boundary):
            # Roll over into a fresh period.  This is the only place where the
            # active ratio may change, so the period that just finished always
            # ran on the old configuration and the next complete period runs on
            # the new one.
            m.d.sync += [
                phase.eq(0),
                output.eq(1),
            ]
            with m.If(has_queued):
                # The queued request becomes effective exactly here.
                m.d.sync += [
                    active.eq(queued),
                    applied_reg.eq(1),
                ]
                with m.If(accept):
                    # A request handed over on this same beat refills the slot;
                    # it takes effect at the following period boundary.
                    m.d.sync += [
                        queued.eq(ratio),
                        has_queued.eq(1),
                    ]
                with m.Else():
                    m.d.sync += has_queued.eq(0)
            with m.Else():
                m.d.sync += applied_reg.eq(0)
                with m.If(accept):
                    # First request while the slot was empty: wait one full
                    # period, so the currently starting period keeps the old
                    # ratio and the change is still aligned to a boundary.
                    m.d.sync += [
                        queued.eq(ratio),
                        has_queued.eq(1),
                    ]
        with m.Else():
            m.d.sync += [
                phase.eq(phase + 1),
                applied_reg.eq(0),
            ]
            with m.If(accept):
                m.d.sync += [
                    queued.eq(ratio),
                    has_queued.eq(1),
                ]
            # The output flips only at the end of each declared phase; because
            # ``active`` is stable for the whole period, neither phase can be
            # shortened by a reconfiguration.
            with m.If(output & (phase == high_beats - 1)):
                m.d.sync += output.eq(0)
            # The low phase starts at ``high_beats`` and runs until the final
            # beat of the period; compare against the full period length so
            # the low phase is never shortened by one input beat.
            with m.If(~output & (phase == active - 1)):
                m.d.sync += output.eq(1)

        return m


if __name__ == "__main__":
    main(GlitchlessDivider())
