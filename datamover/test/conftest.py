"""Shared simulation harness for the fixed width data mover tests.

Phase convention: stimulus waits for a positive edge and then advances one
in-time unit with ``delay(1)`` so all clocked updates and the combinational
handshake signals have settled.  Driving at that point makes the value stable
for the next clock, when it is either accepted or held off by back pressure.
"""

import pytest

from myhdl import (Signal, intbv, ResetSignal, Simulation, StopSimulation,
                   always, delay, instance)

from datamover.datamover import DataMover

WIDTH = 8
DEPTH = 2


class MoverHarness:
    """Wires, drivers and monitors for one DataMover instance."""

    def __init__(self):
        self.clk = Signal(bool(0))
        self.reset = ResetSignal(0, active=1, isasync=False)

        self.i_valid = Signal(bool(0))
        self.i_ready = Signal(bool(0))
        self.i_data = Signal(intbv(0)[WIDTH:])
        self.i_sop = Signal(bool(0))
        self.i_eop = Signal(bool(0))
        self.i_header_good = Signal(bool(0))
        self.i_gap = Signal(bool(0))

        self.o_valid = Signal(bool(0))
        self.o_ready = Signal(bool(0))
        self.o_data = Signal(intbv(0)[WIDTH:])
        self.o_sop = Signal(bool(0))
        self.o_eop = Signal(bool(0))
        self.o_hdr_ok = Signal(bool(0))
        self.o_header_bad = Signal(bool(0))
        self.o_payload_gap = Signal(bool(0))

        self.status_valid = Signal(bool(0))
        self.status = Signal(intbv(0)[2:])
        self.status_pop = Signal(bool(0))

        self.taken_strobe = Signal(bool(0))
        self.taken_data = Signal(intbv(0)[WIDTH:])
        self.taken_sop = Signal(bool(0))
        self.taken_eop = Signal(bool(0))
        self.taken_hdr = Signal(bool(0))
        self.taken_err = Signal(intbv(0)[2:])

        self.accept_count = Signal(intbv(0)[16:])
        self.take_count = Signal(intbv(0)[16:])
        self.error_count = Signal(intbv(0)[16:])
        self.level = Signal(intbv(0, min=0, max=DEPTH + 1))

        self.dut = DataMover(
            self.i_valid, self.i_ready, self.i_data, self.i_sop,
            self.i_eop, self.i_header_good, self.i_gap,
            self.o_valid, self.o_ready, self.o_data, self.o_sop,
            self.o_eop, self.o_hdr_ok, self.o_header_bad,
            self.o_payload_gap, self.status_valid, self.status,
            self.status_pop, self.accept_count, self.take_count,
            self.error_count, self.level, self.taken_strobe,
            self.taken_data, self.taken_sop, self.taken_eop,
            self.taken_hdr, self.taken_err, self.clk, self.reset,
            depth=DEPTH, width=WIDTH)

        self.received = []
        self.accepted_events = []
        self.taken_events = []
        self.status_events = []
        self.accept_cycles = []
        self.take_cycles = []
        self.status_cycles = []
        self.cycle = 0
        # MyHDL clears every Signal back to its init value when a simulation
        # finalizes, so register results are snapshotted into plain Python
        # values just before the run ends.
        self.snapshot = {}

    def clock_gen(self):
        @always(delay(5))
        def drive():
            self.clk.next = not self.clk
        return drive

    def monitors(self):
        last_accept = [0]

        @instance
        def watch():
            while True:
                # Registered taken_* outputs are settled after the edge.
                yield self.clk.posedge
                yield delay(1)
                self.cycle += 1
                accept_now = int(self.accept_count)
                if accept_now > last_accept[0]:
                    self.accepted_events.append(int(self.i_data))
                    self.accept_cycles.append(self.cycle)
                    last_accept[0] = accept_now
                if bool(self.taken_strobe):
                    self.received.append({
                        'data': int(self.taken_data),
                        'sop': bool(self.taken_sop),
                        'eop': bool(self.taken_eop),
                        'hdr_ok': bool(self.taken_hdr),
                        'header_bad': bool(self.taken_err[1]),
                        'payload_gap': bool(self.taken_err[0]),
                    })
                    self.taken_events.append(int(self.taken_data))
                    self.take_cycles.append(self.cycle)
                if bool(self.status_valid) and bool(self.status_pop):
                    self.status_events.append(int(self.status))
                    self.status_cycles.append(self.cycle)
        return watch

    def run(self, stimulus, extra=()):
        """Run clock, monitors and a stimulus generator to completion."""
        max_ticks = [2000]
        ticks = [0]

        @instance
        def watchdog():
            while True:
                yield self.clk.posedge
                yield delay(1)
                ticks[0] += 1
                if ticks[0] > max_ticks[0]:
                    raise RuntimeError(
                        "simulation watchdog: stimulus did not finish "
                        "(ac=%d tc=%d level=%d)"
                        % (self.accept_count, self.take_count, self.level))

        @instance
        def boot():
            yield self.clk.posedge
            yield delay(1)
            self.reset.next = 1
            yield self.clk.posedge
            yield delay(1)
            self.reset.next = 0
            yield from stimulus.gen
            for _ in range(8):
                yield self.clk.posedge
                yield delay(1)
            self.snapshot = {
                'accept_count': int(self.accept_count),
                'take_count': int(self.take_count),
                'error_count': int(self.error_count),
                'level': int(self.level),
                'status_valid': bool(self.status_valid),
            }
            raise StopSimulation

        sim = Simulation(self.clock_gen(), self.monitors(), watchdog, boot,
                         self.dut, *extra)
        sim.run(quiet=1)


@pytest.fixture
def harness():
    return MoverHarness()


def drive_beat(h, data, sop=False, eop=False, hdr_good=True, gap=False):
    """Present one beat; return after the clock on which it is accepted.

    The beat is held stable until a positive edge reports a simultaneous
    ``valid``/``ready`` handshake.  Repeated calls are separated by an idle
    clock so identical values keep independent handshakes.
    """
    h.i_data.next = data
    h.i_sop.next = sop
    h.i_eop.next = eop
    h.i_header_good.next = hdr_good
    h.i_gap.next = gap
    before = int(h.accept_count)
    while True:
        h.i_valid.next = 1
        # This edge either accepts the held beat or applies back pressure.
        yield h.clk.posedge
        yield delay(1)
        if int(h.accept_count) > before:
            break
        # Back pressured: keep the identical beat presented and re-check.
    h.i_valid.next = 0
    h.i_sop.next = 0
    h.i_eop.next = 0
    h.i_gap.next = 0
    # Explicit idle clock keeps adjacent equal-valued beats independent.
    yield h.clk.posedge
    yield delay(1)


def idle_cycles(h, n):
    h.i_valid.next = 0
    h.i_gap.next = 0
    for _ in range(n):
        yield h.clk.posedge
        yield delay(1)


def drain_output(h, n, ready_pattern=None):
    """Consume ``n`` output beats; ``ready_pattern`` is a cyclic bool list."""
    got = 0
    index = 0
    before = len(h.received)
    while got < n:
        h.o_ready.next = (True if ready_pattern is None
                          else bool(ready_pattern[index % len(ready_pattern)]))
        yield h.clk.posedge
        yield delay(1)
        got = len(h.received) - before
        index += 1
    h.o_ready.next = 0


def pop_statuses(h, n):
    h.status_pop.next = 1
    before = len(h.status_events)
    got = 0
    while got < n:
        yield h.clk.posedge
        yield delay(1)
        got = len(h.status_events) - before
    h.status_pop.next = 0


def gap_pulse(h):
    """Pulse the visible missing-beat indicator for one full clock."""
    h.i_gap.next = 1
    yield h.clk.posedge
    yield delay(1)
    h.i_gap.next = 0
