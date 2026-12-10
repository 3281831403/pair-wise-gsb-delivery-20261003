"""Native MyHDL checks for the edge capture channel."""

from myhdl import (
    Signal,
    Simulation,
    StopSimulation,
    always,
    block,
    delay,
    instance,
    intbv,
)

from edge_capture import EventChannel


@block
def bench(depth=4):
    clock = Signal(bool(0))
    reset = Signal(bool(1))
    sig = Signal(intbv(0)[1:])
    enable = Signal(bool(1))
    rd_ack = Signal(bool(0))
    tick = Signal(intbv(0)[8:])
    event_stb = Signal(bool(0))
    polarity = Signal(intbv(0)[1:])
    empty = Signal(bool(1))
    full = Signal(bool(0))
    overflow = Signal(bool(0))
    record = Signal(intbv(0)[9:])

    dut = EventChannel(
        sig, enable, rd_ack, tick, clock, reset,
        event_stb, polarity, empty, full, overflow, record,
        depth=depth, tick_width=8,
    )

    accepted = []

    @always(delay(5))
    def clkgen():
        clock.next = not clock

    @always(clock.posedge)
    def tickgen():
        tick.next = tick + 1

    @always(clock.posedge)
    def monitor():
        if event_stb:
            accepted.append((int(tick), int(record) >> 8))

    @instance
    def stimulus():
        # Release reset while sig is already high: that level is a baseline.
        yield clock.negedge
        sig.next = 1
        reset.next = 0
        yield clock.posedge
        yield delay(1)
        assert not event_stb and empty and not overflow

        # One more baseline cycle, then a real falling edge.
        yield clock.negedge
        yield clock.posedge
        yield delay(1)
        assert not event_stb

        yield clock.negedge
        sig.next = 0
        yield clock.posedge
        yield delay(1)
        assert event_stb and not empty
        assert (int(record) >> 8) == 0

        # Stable level for several cycles must never retrigger.
        for _ in range(4):
            yield clock.negedge
            yield clock.posedge
            yield delay(1)
            assert not event_stb

        # Rising edge is the second accepted event_stb.
        yield clock.negedge
        sig.next = 1
        yield clock.posedge
        yield delay(1)
        assert event_stb
        assert not full and not empty
        head_pols = []
        head_pols.append(int(record) >> 8)
        yield clock.negedge
        rd_ack.next = 1
        yield clock.posedge
        yield delay(1)
        rd_ack.next = 0
        head_pols.append(int(record) >> 8)
        yield clock.negedge
        rd_ack.next = 1
        yield clock.posedge
        yield delay(1)
        rd_ack.next = 0
        assert head_pols == [0, 1], head_pols
        assert empty

        # Pause the channel; level changes while paused stay invisible.
        yield clock.negedge
        enable.next = 0
        sig.next = 0
        for _ in range(3):
            yield clock.negedge
            yield clock.posedge
            yield delay(1)
            assert not event_stb
        assert empty and not overflow

        # Re-enabling arms again instead of firing.
        yield clock.negedge
        enable.next = 1
        yield clock.posedge
        yield delay(1)
        assert not event_stb and empty

        # Back-to-back edges: only depth fit, the rest raise overflow.
        level = 0
        for _ in range(depth + 2):
            level = 1 - level
            yield clock.negedge
            sig.next = level
            yield clock.posedge
            yield delay(1)
        assert full and overflow

        # A read when full frees one slot; confirmed records stay intact.
        yield clock.negedge
        rd_ack.next = 1
        yield clock.posedge
        yield delay(1)
        rd_ack.next = 0
        assert not full and overflow

        print("accepted events:", accepted)
        raise StopSimulation

    return dut, clkgen, tickgen, monitor, stimulus


def main():
    Simulation(bench()).run()
    print("smoke test passed")


if __name__ == "__main__":
    main()


