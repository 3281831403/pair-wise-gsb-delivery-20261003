"""Connection of the existing stopwatch BCD counter to a scanned display."""

from myhdl import always, always_comb, block, intbv, Signal

try:
    from .seg7_mux import Seg7Mux
except ImportError:  # examples are normally executed from this directory
    from seg7_mux import Seg7Mux


@block
def BcdDisplayMux(seg, digit_sel, blank, frame, active_data,
                  tens, ones, tenths, sample, ready, accept,
                  clear, reset, clock,
                  frame_cycles=192, blank_cycles=4):
    """Drive the stopwatch's three BCD digits on one shared segment bus.

    ``tens``, ``ones`` and ``tenths`` are the existing BCD outputs.  The
    display samples them only when ``sample`` is pulsed, at a frame boundary.
    ``active_data`` is the packed BCD value used for the whole frame.
    """

    packed = Signal(intbv(0)[12:])

    @always_comb
    def pack_digits():
        packed.next[4:0] = tenths
        packed.next[8:4] = ones
        packed.next[12:8] = tens

    display = Seg7Mux(
        seg, digit_sel, blank, frame, active_data, packed, sample, ready,
        accept, clear, reset, clock, digits=3, frame_cycles=frame_cycles,
        blank_cycles=blank_cycles, brightness_budget=20,
    )

    return pack_digits, display


@block
def BcdCounter(tens, ones, tenths, startstop, clear, reset, tick):
    """Rate counter with the same BCD behavior as the original TimeCount."""

    seen = Signal(bool(0))
    counting = Signal(bool(0))
    increment = Signal(bool(0))

    @always_comb
    def next_increment():
        if startstop and not seen:
            increment.next = not counting
        else:
            increment.next = counting

    @always(tick.posedge, reset.posedge)
    def count():
        if reset:
            tens.next = 0
            ones.next = 0
            tenths.next = 0
            seen.next = 0
            counting.next = 0
        elif clear:
            tens.next = 0
            ones.next = 0
            tenths.next = 0
            seen.next = 0
            counting.next = 0
        else:
            if startstop and not seen:
                seen.next = 1
                counting.next = not counting
            elif not startstop:
                seen.next = 0

            if increment:
                if tenths == 9:
                    tenths.next = 0
                    if ones == 9:
                        ones.next = 0
                        if tens == 5:
                            tens.next = 0
                        else:
                            tens.next = tens + 1
                    else:
                        ones.next = ones + 1
                else:
                    tenths.next = tenths + 1

    return next_increment, count


@block
def StopWatchMux(seg, digit_sel, blank, frame, active_data,
                 ready, accept, startstop, clear, tick, clock, reset,
                 frame_cycles=192, blank_cycles=4):
    """Multiplexed version of the original three-digit stopwatch.

    ``tick`` is the original 10 Hz counter clock and ``clock`` is the faster
    display scan clock.  The BCD counter outputs are sampled once per tick, so
    a carry of tens and ones is captured as one BCD value and appears as one
    coherent frame rather than as a mixture of old and new digits.
    """

    tens = Signal(intbv(0)[4:])
    ones = Signal(intbv(0)[4:])
    tenths = Signal(intbv(0)[4:])
    sample = Signal(bool(0))
    tick_q1 = Signal(bool(0))
    tick_q2 = Signal(bool(0))

    timecount = BcdCounter(tens, ones, tenths, startstop, clear, reset, tick)

    # Sample after the BCD counter has settled.  The two-stage history also
    # makes the sample pulse independent of the scan/counter clock phase.
    @always(clock.posedge, reset.posedge)
    def sample_tick():
        if reset:
            tick_q1.next = 0
            tick_q2.next = 0
            sample.next = 0
        elif clear:
            tick_q1.next = 0
            tick_q2.next = 0
            sample.next = 0
        else:
            tick_q1.next = tick
            tick_q2.next = tick_q1
            sample.next = tick_q1 and not tick_q2

    display = BcdDisplayMux(
        seg, digit_sel, blank, frame, active_data, tens, ones, tenths,
        sample, ready, accept, clear, reset, clock,
        frame_cycles=frame_cycles, blank_cycles=blank_cycles,
    )

    return timecount, sample_tick, display
