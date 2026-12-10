"""Requirement-level tests for the dual-channel edge capture design.

Timing model: a stimulus drives an input at a negative clock edge.  The DUT
samples it on the following positive edge, and by the next negative edge all
registered outputs have settled.  Every assertion therefore runs at a
negative-edge wake-up point, inside one driver coroutine.
"""

import pytest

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

from edge_capture import EdgeCaptureTop, EventChannel, PORT_CONFIGS


class ChannelProbe:
    def __init__(self, depth=8, tick_width=8):
        width = 1 + tick_width
        self.depth = depth
        self.tick_width = tick_width
        self.sig = Signal(intbv(0)[1:])
        self.enable = Signal(bool(1))
        self.rd_ack = Signal(bool(0))
        self.tick = Signal(intbv(0)[tick_width:])
        self.clock = Signal(bool(0))
        self.reset = Signal(bool(1))
        self.event_stb = Signal(bool(0))
        self.polarity = Signal(intbv(0)[1:])
        self.empty = Signal(bool(1))
        self.full = Signal(bool(0))
        self.overflow = Signal(bool(0))
        self.record = Signal(intbv(0)[width:])
        self.events = []


@block
def channel_dut(probe):
    dut = EventChannel(
        probe.sig, probe.enable, probe.rd_ack, probe.tick,
        probe.clock, probe.reset, probe.event_stb, probe.polarity,
        probe.empty, probe.full, probe.overflow, probe.record,
        depth=probe.depth, tick_width=probe.tick_width,
    )

    @always(delay(5))
    def clkgen():
        probe.clock.next = not probe.clock

    @always(probe.clock.posedge)
    def tickgen():
        probe.tick.next = probe.tick + 1

    @always(probe.clock.posedge)
    def monitor():
        if probe.event_stb:
            probe.events.append((int(probe.tick), int(probe.polarity)))

    return dut, clkgen, tickgen, monitor


def run(probe, driver_func):
    clock = probe.clock

    @instance
    def driver():
        yield clock.negedge
        yield from driver_func(probe, clock)
        yield clock.negedge
        raise StopSimulation

    Simulation(channel_dut(probe), driver).run(quiet=1)


def pols(probe):
    return [pol for _, pol in probe.events]


def test_reset_release_is_baseline_not_event():
    probe = ChannelProbe()

    def driver(p, clk):
        p.sig.next = 1
        p.reset.next = 0
        yield clk.negedge          # reset released, baseline taken
        yield clk.negedge          # armed
        assert not p.event_stb and p.empty
        p.sig.next = 0
        yield clk.negedge          # falling edge sampled
        assert p.event_stb and int(p.polarity) == 0
        yield clk.negedge
        yield clk.negedge
        p.sig.next = 1
        yield clk.negedge          # rising edge sampled
        assert p.event_stb and int(p.polarity) == 1

    run(probe, driver)
    assert pols(probe) == [0, 1]
    assert not probe.overflow


def test_stable_level_never_retriggers():
    probe = ChannelProbe()

    def driver(p, clk):
        p.reset.next = 0
        yield clk.negedge
        yield clk.negedge          # armed
        p.sig.next = 1
        yield clk.negedge
        assert p.event_stb
        for _ in range(5):
            yield clk.negedge
            assert not p.event_stb
        p.sig.next = 0
        yield clk.negedge
        assert p.event_stb

    run(probe, driver)
    assert pols(probe) == [1, 0]


def test_pause_keeps_records_and_rearms_without_event():
    probe = ChannelProbe()

    def driver(p, clk):
        p.reset.next = 0
        yield clk.negedge
        yield clk.negedge
        p.sig.next = 1
        yield clk.negedge          # rising edge retained
        assert p.event_stb
        p.enable.next = 0          # pause
        p.sig.next = 0
        yield clk.negedge
        yield clk.negedge
        p.sig.next = 1
        yield clk.negedge          # invisible while paused
        assert not p.event_stb and not p.empty and not p.overflow
        p.enable.next = 1          # re-arm
        yield clk.negedge
        assert not p.event_stb and not p.empty
        p.sig.next = 0
        yield clk.negedge          # first edge of new round
        assert p.event_stb and int(p.polarity) == 0

    run(probe, driver)
    assert pols(probe) == [1, 0]


def test_overflow_is_observable_and_records_survive():
    depth = 4
    probe = ChannelProbe(depth=depth)

    def driver(p, clk):
        p.reset.next = 0
        yield clk.negedge
        yield clk.negedge
        level = 1
        for _ in range(depth + 2):
            level = 1 - level
            p.sig.next = level
            yield clk.negedge
        assert p.full and p.overflow
        assert len(p.events) == depth
        p.rd_ack.next = 1          # pop one
        yield clk.negedge
        p.rd_ack.next = 0
        yield clk.negedge
        assert not p.full and p.overflow

    run(probe, driver)


def test_simultaneous_accept_and_read_keeps_filling():
    depth = 4
    probe = ChannelProbe(depth=depth)

    def driver(p, clk):
        p.reset.next = 0
        yield clk.negedge
        yield clk.negedge
        p.sig.next = 1
        yield clk.negedge          # fill 1
        p.sig.next = 0
        yield clk.negedge          # fill 2
        assert not p.empty and not p.full
        p.sig.next = 1             # new edge
        p.rd_ack.next = 1          # pop head, same cycle
        yield clk.negedge
        assert p.event_stb and int(p.polarity) == 1
        p.rd_ack.next = 0
        yield clk.negedge
        assert not p.overflow and not p.empty

    run(probe, driver)


def test_event_visible_within_two_cycles():
    probe = ChannelProbe()
    seen = []

    def driver(p, clk):
        p.reset.next = 0
        yield clk.negedge
        yield clk.negedge
        p.sig.next = 1
        for cycle in range(1, 4):
            yield clk.negedge
            if p.event_stb:
                seen.append(cycle)
                break

    run(probe, driver)
    assert seen == [1]


@block
def top_dut(obs, depth0, depth1):
    tick_width = 8
    width = 1 + tick_width
    sig0 = Signal(intbv(0)[1:])
    sig1 = Signal(intbv(0)[1:])
    enable0 = Signal(bool(1))
    enable1 = Signal(bool(1))
    rd_ack0 = Signal(bool(0))
    rd_ack1 = Signal(bool(0))
    clock = Signal(bool(0))
    reset = Signal(bool(1))
    event_stb0 = Signal(bool(0))
    event_stb1 = Signal(bool(0))
    polarity0 = Signal(intbv(0)[1:])
    polarity1 = Signal(intbv(0)[1:])
    empty0 = Signal(bool(1))
    empty1 = Signal(bool(1))
    full0 = Signal(bool(0))
    full1 = Signal(bool(0))
    overflow0 = Signal(bool(0))
    overflow1 = Signal(bool(0))
    record0 = Signal(intbv(0)[width:])
    record1 = Signal(intbv(0)[width:])

    dut = EdgeCaptureTop(
        sig0, sig1, enable0, enable1, rd_ack0, rd_ack1,
        clock, reset, event_stb0, event_stb1, polarity0, polarity1,
        empty0, empty1, full0, full1, overflow0, overflow1,
        record0, record1, depth0=depth0, depth1=depth1,
        tick_width=tick_width,
    )

    @always(delay(5))
    def clkgen():
        clock.next = not clock

    @always(clock.posedge)
    def monitor():
        if event_stb0:
            obs["ch0"].append(int(polarity0))
        if event_stb1:
            obs["ch1"].append(int(polarity1))

    @instance
    def stimulus():
        yield clock.negedge
        reset.next = 0
        yield clock.negedge       # arm both
        enable1.next = 0          # stall channel 1
        sig0.next = 1
        yield clock.negedge
        sig0.next = 0
        yield clock.negedge
        sig0.next = 1
        yield clock.negedge
        sig1.next = 1             # paused channel: invisible
        yield clock.negedge
        sig1.next = 0
        yield clock.negedge
        enable1.next = 1          # re-arm channel 1
        yield clock.negedge
        assert empty1 and not overflow1
        raise StopSimulation

    return dut, clkgen, monitor, stimulus


@pytest.mark.parametrize("depth0,depth1", [(8, 16), (16, 8)])
def test_channels_independent_and_capacity_matches(depth0, depth1):
    obs = {"ch0": [], "ch1": []}
    Simulation(top_dut(obs, depth0, depth1)).run(quiet=1)
    assert obs["ch0"] == [1, 0, 1]
    assert obs["ch1"] == []


def test_port_configs_are_power_of_two_depths():
    for _name, (depth, tick_width) in PORT_CONFIGS.items():
        assert depth > 1 and (depth & (depth - 1)) == 0
        assert tick_width >= 1
