"""Bounded pulse/event synchronizer between two asynchronous clock domains.

Unlike :class:`amaranth.lib.cdc.PulseSynchronizer`, which silently merges
back-to-back input pulses, :class:`PulseFIFO` counts every accepted event.
The fast ("produce") domain receives a ready/valid handshake so it can tell
exactly which event has been admitted; the slow ("consume") domain drains the
queue one event at a time with an explicit acknowledge.

The queue stores *no data*: an event is a pure pulse, and the only state is a
pair of clock-domain crossing Gray-code pointers (i.e. control state). Growing
the capacity costs wider pointer counters and synchronizers, never a wide
data slot per pending event.
"""

from amaranth.hdl import *
from amaranth.lib.cdc import FFSynchronizer, AsyncFFSynchronizer
from amaranth.utils import ceil_log2


__all__ = ["PulseFIFO"]


def _gray_encode(value):
    return value ^ value[1:]


def _gray_decode(value):
    rhs = Const(0)
    result = [None] * len(value)
    for index in reversed(range(len(value))):
        rhs = rhs ^ value[index]
        result[index] = rhs
    return Cat(*result)


class PulseFIFO(Elaboratable):
    """Count pulses from ``f_domain`` and deliver them one by one in ``s_domain``.

    Parameters
    ----------
    depth : int
        Maximum number of events that may be pending at once. Must be a power
        of two; the write side sees ``f_ready`` low exactly when this many
        events have been accepted and not yet acknowledged.
    f_domain, s_domain : str
        Fast (producing) and slow (consuming) clock domain names. There is no
        required frequency ratio; either clock may be the faster one.
    simple : bool
        When ``True``, instantiate the legacy single-outstanding-event toggle
        synchronizer (depth effectively 1, no back-to-back input bursts). The
        interface is identical, so a low-speed deployment can keep the simple
        implementation while sharing the same testbench.
    stages : int, >= 2
        Number of flip-flops in each clock-domain crossing synchronizer.

    Attributes
    ----------
    f_event : Signal(1), in
        Event request in the fast domain. Only takes effect when ``f_ready``
        is high; a request while full is refused and must be retried.
    f_ready : Signal(1), out
        High when at least one slot is free this clock cycle.
    f_level : Signal(range(depth + 1)), out
        Number of pending events as observed from the fast domain.
    s_pulse : Signal(1), out
        One-cycle pulse in the slow domain, raised once per accepted event in
        the original order.
    s_ack : Signal(1), in
        Acknowledge from the slow-domain consumer. May be held low for any
        number of cycles to stall; while stalled ``s_pulse`` stays low and no
        event is consumed.
    s_level : Signal(range(depth + 1)), out
        Number of pending events as observed from the slow domain.
    rst : Signal(1), in
        Asynchronous reset. Asynchronously asserted in either domain's time
        frame and synchronously released inside each domain. After release the
        queue is guaranteed empty, so every count still pending when reset was
        asserted belongs unambiguously to the old batch.

    Observation interface
    ---------------------
    After elaboration, ``self._probe`` maps internal control signals (crossing
    pointers and the empty flag) to named signals. It is not part of the
    functional contract and exists so testbenches can count events from the
    CDC-stable pointers rather than sampling combinational strobes.
    """

    def __init__(self, depth, *, f_domain="fast", s_domain="slow",
                 simple=False, stages=2):
        if not isinstance(depth, int) or depth < 1:
            raise TypeError(f"Depth must be a positive integer, not {depth!r}")
        if depth != 1 << ceil_log2(depth):
            raise ValueError("PulseFIFO only supports depths that are powers of 2; "
                             f"requested depth {depth} is not")
        if not simple and depth < 2:
            raise ValueError(
                "Bounded FIFO mode requires depth >= 2 so the Gray-code "
                "full/empty pointers have at least two bits; use simple=True "
                "for a single outstanding event")
        if not isinstance(stages, int) or stages < 2:
            raise ValueError("Synchronization stage count may not safely be less than 2")

        self.depth = depth
        self.simple = simple
        self._f_domain = f_domain
        self._s_domain = s_domain
        self._stages = stages

        self.rst = Signal()
        self.f_event = Signal()
        self.f_ready = Signal()
        self.s_ack = Signal()
        self.s_pulse = Signal()
        # FIFO levels are pointer differences, so give them the full pointer
        # width; simple mode only ever holds 0 or 1.
        level_bits = (ceil_log2(depth) + 1) if not simple else 1
        self.f_level = Signal(level_bits)
        self.s_level = Signal(level_bits)

    def elaborate(self, platform):
        m = Module()

        # The fast-domain reset is asynchronously asserted and synchronously
        # released; forward the same reset to the slow domain through its own
        # async-set/sync-release synchronizer. Both domains therefore leave
        # reset with every pointer at zero and the queue definitionally empty.
        f_rst = ResetSignal(domain=self._f_domain, allow_reset_less=True)
        s_rst = Signal()
        m.submodules.rst_cdc = AsyncFFSynchronizer(
            f_rst, s_rst, o_domain=self._s_domain, stages=self._stages)

        if self.simple:
            self._elaborate_simple(m, s_rst)
        else:
            self._elaborate_fifo(m, s_rst)

        return m

    def _elaborate_simple(self, m, s_rst):
        # Toggle-handshake pulse synchronizer: one outstanding event max.
        f_toggle = Signal()
        s_toggle = Signal()
        s_prev = Signal(reset_less=True)
        consume_count = Signal(ceil_log2(self.depth + 1) + 8,
                               reset_less=True)

        m.submodules.toggle_cdc = FFSynchronizer(
            f_toggle, s_toggle, o_domain=self._s_domain, stages=self._stages,
            reset_less=True)

        do_accept = self.f_ready & self.f_event
        m.d[self._f_domain] += f_toggle.eq(f_toggle ^ do_accept)
        m.d.comb += self.f_ready.eq(~self.f_level)
        m.d[self._f_domain] += self.f_level.eq(do_accept)

        m.d.comb += self.s_pulse.eq(s_toggle ^ s_prev)
        with m.If(s_rst):
            # Snap the slow side to the (reset) producer state so no event from
            # the old batch can leak out after the clearing boundary.
            m.d[self._s_domain] += [
                s_prev.eq(s_toggle),
                consume_count.eq(0),
            ]
        with m.Else():
            m.d[self._s_domain] += [
                s_prev.eq(s_toggle),
                # Count delivered pulses; s_ack lets a consumer hold off the
                # bookkeeping while a pulse remains visibly asserted.
                consume_count.eq(consume_count +
                                 (self.s_pulse & self.s_ack)),
            ]
        with m.If(s_rst):
            m.d[self._s_domain] += self.s_level.eq(0)
        with m.Else():
            m.d[self._s_domain] += self.s_level.eq(s_toggle ^ s_prev)
        self._probe = {"consume_s_bin": consume_count}

    def _elaborate_fifo(self, m, s_rst):
        pointer_bits = ceil_log2(self.depth) + 1

        do_produce = self.f_ready & self.f_event
        # The consume strobe is qualified by the combinational non-empty flag,
        # exactly like the r_rdy & r_en read of a standard async FIFO. The
        # consumer only acknowledges while s_pulse is observed high.
        do_consume = self.s_pulse & self.s_ack

        # Fast-domain produce pointer.
        produce_f_bin = Signal(pointer_bits)
        produce_f_nxt = Signal(pointer_bits)
        m.d.comb += produce_f_nxt.eq(produce_f_bin + do_produce)
        m.d[self._f_domain] += produce_f_bin.eq(produce_f_nxt)

        produce_f_gry = Signal(pointer_bits)
        m.d[self._f_domain] += produce_f_gry.eq(_gray_encode(produce_f_nxt))

        # Slow-domain consume pointer. Both registers are reset_less: the
        # forwarded reset below forces them rather than the domain reset wire.
        consume_s_bin = Signal(pointer_bits, reset_less=True)
        consume_s_nxt = Signal(pointer_bits)
        m.d.comb += consume_s_nxt.eq(consume_s_bin + do_consume)
        m.d[self._s_domain] += consume_s_bin.eq(consume_s_nxt)

        consume_s_gry = Signal(pointer_bits, reset_less=True)
        m.d[self._s_domain] += consume_s_gry.eq(_gray_encode(consume_s_nxt))

        # Cross the pointers.
        produce_s_gry = Signal(pointer_bits)
        m.submodules.produce_cdc = FFSynchronizer(
            produce_f_gry, produce_s_gry, o_domain=self._s_domain,
            stages=self._stages, reset_less=True)

        consume_f_gry = Signal(pointer_bits)
        m.submodules.consume_cdc = FFSynchronizer(
            consume_s_gry, consume_f_gry, o_domain=self._f_domain,
            stages=self._stages)

        consume_f_bin = Signal(pointer_bits)
        m.d[self._f_domain] += consume_f_bin.eq(_gray_decode(consume_f_gry))
        produce_s_bin = Signal(pointer_bits)
        m.d[self._s_domain] += produce_s_bin.eq(_gray_decode(produce_s_gry))

        # Pending counts, one per domain. The slow count is registered so it
        # can be forced to zero by the forwarded reset without a driver clash.
        m.d[self._f_domain] += self.f_level.eq(produce_f_bin - consume_f_bin)

        # Full/empty flags. Full is decoded on Gray codes in the fast domain;
        # empty compares the synchronized binary pointers in the slow domain.
        f_full = Signal()
        s_empty = Signal()
        m.d.comb += [
            s_empty.eq(consume_s_bin == produce_s_bin),
            self.f_ready.eq(~f_full),
            self.s_pulse.eq(~s_empty),
        ]
        if pointer_bits == 2:
            # Depth 2: full when the 2-bit Gray codes differ in the MSB only.
            m.d.comb += f_full.eq(
                (produce_f_gry[-1] != consume_f_gry[-1]) &
                (produce_f_gry[0] == consume_f_gry[0]))
        else:
            m.d.comb += f_full.eq(
                (produce_f_gry[-1] != consume_f_gry[-1]) &
                (produce_f_gry[-2] != consume_f_gry[-2]) &
                (produce_f_gry[:-2] == consume_f_gry[:-2]))
        self._probe = {
            "s_empty": s_empty,
            "consume_s_bin": consume_s_bin,
            "produce_s_bin": produce_s_bin,
            "consume_s_nxt": consume_s_nxt,
            "produce_f_gry": produce_f_gry,
            "produce_s_gry": produce_s_gry,
            "consume_s_gry": consume_s_gry,
            "produce_f_bin": produce_f_bin,
        }

        # Reset: force the slow-domain pointers onto the (zeroed) produce
        # pointer so the queue becomes empty immediately on this side too,
        # and no in-flight old-batch event survives the clearing boundary.
        with m.If(s_rst):
            m.d.comb += s_empty.eq(1)
            m.d[self._s_domain] += [
                consume_s_gry.eq(produce_s_gry),
                consume_s_bin.eq(produce_s_bin),
                self.s_level.eq(0),
            ]
        with m.Else():
            m.d[self._s_domain] += self.s_level.eq(
                produce_s_bin - consume_s_bin)
