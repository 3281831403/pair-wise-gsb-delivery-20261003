"""Property tests for the fixed width data mover.

Each test maps to one behavioural guarantee from the design brief:
handshake based acceptance, independent header/payload error state, bounded
in-flight storage, full throughput on the continuously ready path and fully
assigned (latch free) sequential bookkeeping.
"""

from myhdl import instance, delay

from datamover.test.conftest import (
    DEPTH,
    drive_beat,
    gap_pulse,
    idle_cycles,
)
from datamover.datamover import (
    STATUS_GOOD,
    STATUS_HEADER_BAD,
    STATUS_PAYLOAD_GAP,
    err_code,
)


def consumer(h, n, ready_pattern=None):
    """Parallel consumer; ``ready_pattern`` is a cyclic bool list."""
    got = 0
    index = 0
    while got < n:
        h.o_ready.next = (True if ready_pattern is None
                          else bool(ready_pattern[index % len(ready_pattern)]))
        yield h.clk.posedge
        yield delay(1)
        got = len(h.received)
        index += 1
    h.o_ready.next = 0


def status_consumer(h, n):
    h.status_pop.next = 1
    while len(h.status_events) < n:
        yield h.clk.posedge
        yield delay(1)
    h.status_pop.next = 0


def test_good_small_frame_flows_through(harness):
    h = harness

    @instance
    def stim():
        yield from drive_beat(h, 0x11, sop=True, hdr_good=True)
        yield from drive_beat(h, 0x22)
        yield from drive_beat(h, 0x33, eop=True)

    h.run(stim, extra=(consumer(h, 3),
                       status_consumer(h, 1)))

    assert [b['data'] for b in h.received] == [0x11, 0x22, 0x33]
    assert h.received[0]['sop'] is True
    assert h.received[-1]['eop'] is True
    assert all(not b['header_bad'] and not b['payload_gap']
               for b in h.received)
    assert h.status_events == [STATUS_GOOD]
    assert h.snapshot['accept_count'] == 3
    assert h.snapshot['take_count'] == 3
    assert h.snapshot['error_count'] == 0


def test_corrupted_header_is_independent_error(harness):
    h = harness

    @instance
    def stim():
        yield from drive_beat(h, 0x44, sop=True, eop=True, hdr_good=False)
        # The following normal small frame with the same data stays clean:
        # un-recheckable header evidence cannot leak into the new frame.
        yield from drive_beat(h, 0x44, sop=True, eop=True, hdr_good=True)

    h.run(stim, extra=(consumer(h, 2),
                       status_consumer(h, 2)))

    assert h.received[0]['hdr_ok'] is False
    assert h.received[0]['header_bad'] is True
    assert h.received[0]['payload_gap'] is False
    assert h.received[1]['hdr_ok'] is True
    assert h.received[1]['header_bad'] is False
    assert h.status_events == [STATUS_HEADER_BAD, STATUS_GOOD]
    assert h.snapshot['error_count'] == 1


def test_payload_gap_is_distinct_from_header_failure(harness):
    h = harness

    @instance
    def stim():
        yield from drive_beat(h, 0x55, sop=True, hdr_good=True)
        yield from gap_pulse(h)
        yield from drive_beat(h, 0x66, eop=True)

    h.run(stim, extra=(consumer(h, 2),
                       status_consumer(h, 1)))

    assert h.received[0]['hdr_ok'] is True
    assert h.received[0]['header_bad'] is False
    assert h.received[-1]['payload_gap'] is True
    assert h.status_events == [STATUS_PAYLOAD_GAP]
    assert h.snapshot['error_count'] == 1


def test_identical_adjacent_inputs_keep_separate_identity(harness):
    h = harness

    @instance
    def stim():
        for _ in range(2):
            yield from drive_beat(h, 0x77, sop=True, eop=True,
                                  hdr_good=True)

    h.run(stim, extra=(consumer(h, 2),
                       status_consumer(h, 2)))

    assert [b['data'] for b in h.received] == [0x77, 0x77]
    assert [b['sop'] for b in h.received] == [True, True]
    assert h.status_events == [STATUS_GOOD, STATUS_GOOD]
    assert h.snapshot['accept_count'] == 2
    assert h.snapshot['take_count'] == 2


def test_no_success_concluded_before_acceptance(harness):
    """Holding valid low must never create an accept or success event."""
    h = harness

    @instance
    def stim():
        h.i_data.next = 0x88
        h.i_sop.next = True
        h.i_eop.next = True
        h.i_header_good.next = True
        yield from idle_cycles(h, 4)
        assert int(h.accept_count) == 0
        assert int(h.take_count) == 0
        assert bool(h.status_valid) is False
        yield from drive_beat(h, 0x88, sop=True, eop=True)

    h.run(stim, extra=(consumer(h, 1),
                       status_consumer(h, 1)))

    assert h.status_events == [STATUS_GOOD]
    assert h.snapshot['accept_count'] == 1


def test_backpressure_only_stalls_independent_request(harness):
    h = harness
    saw_full = [False]

    @instance
    def gated_consumer():
        h.o_ready.next = 0
        while saw_full[0] is False:
            yield h.clk.posedge
            yield delay(1)
            if int(h.level) >= DEPTH:
                saw_full[0] = True
        drained = 0
        while drained < 3:
            h.o_ready.next = 1
            yield h.clk.posedge
            yield delay(1)
            drained = len(h.received)
        h.o_ready.next = 0

    @instance
    def stim():
        yield from drive_beat(h, 0x10, sop=True)
        yield from drive_beat(h, 0x20)
        # Only depth beats fit; this request stalls until a take frees room.
        yield from drive_beat(h, 0x30, eop=True)

    h.run(stim, extra=(gated_consumer,))

    assert saw_full[0] is True
    assert [b['data'] for b in h.received] == [0x10, 0x20, 0x30]
    assert h.snapshot['accept_count'] == 3
    assert h.snapshot['take_count'] == 3


def test_inflight_level_never_exceeds_depth(harness):
    h = harness
    observed_max = [0]

    @instance
    def check_level():
        while True:
            yield h.clk.posedge
            yield delay(1)
            observed_max[0] = max(observed_max[0], int(h.level))
            assert int(h.level) <= DEPTH

    @instance
    def stim():
        h.o_ready.next = 0
        for value in range(DEPTH):
            yield from drive_beat(h, value + 1,
                                  sop=(value == 0),
                                  eop=(value == DEPTH - 1))
        assert int(h.level) == DEPTH
        yield from consumer(h, DEPTH, ready_pattern=[1, 0, 1])

    h.run(stim, extra=(check_level,))

    assert observed_max[0] == DEPTH


def test_continuous_ready_path_keeps_one_beat_per_cycle(harness):
    h = harness
    beats = 12

    @instance
    def stim():
        h.o_ready.next = 1
        h.i_header_good.next = 1
        for value in range(beats):
            # Hold valid continuously: the per-cycle guarantee applies to a
            # back-to-back stream with no idle clock.
            h.i_data.next = value + 1
            h.i_sop.next = value == 0
            h.i_eop.next = value == beats - 1
            h.i_valid.next = 1
            yield h.clk.posedge
            yield delay(1)
        h.i_valid.next = 0
        h.i_sop.next = 0
        h.i_eop.next = 0
        while int(h.take_count) < beats:
            yield h.clk.posedge
            yield delay(1)
        h.o_ready.next = 0

    h.run(stim)

    accept_cycles = h.accept_cycles
    take_cycles = h.take_cycles
    assert len(accept_cycles) == beats
    assert len(take_cycles) == beats
    accept_gaps = [b - a for a, b in zip(accept_cycles, accept_cycles[1:])]
    take_gaps = [b - a for a, b in zip(take_cycles, take_cycles[1:])]
    assert all(gap == 1 for gap in accept_gaps)
    assert all(gap == 1 for gap in take_gaps)
    assert take_cycles[0] - accept_cycles[0] <= 2


def test_first_word_visible_within_two_clocks(harness):
    h = harness
    visible_cycle = [None]

    @instance
    def stim():
        h.o_ready.next = 1
        yield from drive_beat(h, 0xAB, sop=True, eop=True)
        while visible_cycle[0] is None:
            yield h.clk.negedge
            if bool(h.o_valid):
                visible_cycle[0] = h.cycle

    h.run(stim)

    assert visible_cycle[0] - h.accept_cycles[0] <= 2


def test_status_settles_within_two_clocks_after_header(harness):
    h = harness

    @instance
    def stim():
        yield from drive_beat(h, 0x91, sop=True, hdr_good=True)
        yield from drive_beat(h, 0x92, eop=True)

    h.run(stim, extra=(consumer(h, 2),
                       status_consumer(h, 1)))

    assert h.status_cycles[0] - h.accept_cycles[0] <= 2


def test_repeated_equal_value_does_not_retrigger_handshake(harness):
    h = harness

    @instance
    def stim():
        h.i_data.next = 0x63
        h.i_sop.next = True
        h.i_eop.next = True
        h.i_header_good.next = True
        h.i_valid.next = 1
        yield h.clk.posedge
        yield delay(1)
        # Keep the same driven value but drop valid: no second accept.
        h.i_valid.next = 0
        yield from idle_cycles(h, 5)
        assert int(h.accept_count) == 1

    h.run(stim, extra=(consumer(h, 1),))

    assert h.snapshot['accept_count'] == 1
    assert h.snapshot['take_count'] == 1


def test_error_code_encoding():
    assert err_code(False, False) == 0
    assert err_code(False, True) == 1
    assert err_code(True, False) == 2
    assert err_code(True, True) == 3

