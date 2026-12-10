#!/usr/bin/env python3

#
# This file is part of LiteICLink.
#
# Copyright (c) 2026 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

import unittest

from migen import *

from litex.gen import *
from litex.gen.sim import *

from liteiclink.serdes.activity import ActivityMonitor, ACTIVITY_DATA, ACTIVITY_OOB, ACTIVITY_NONE

# DUT / helpers ------------------------------------------------------------------------------------

def send_beat(mon, data, blank=0):
    """Drive one accepted valid beat and end one cycle later, when its event is observable."""
    yield mon.sink.valid.eq(1)
    yield mon.sink.data.eq(data)
    yield mon.blank.eq(blank)
    yield
    assert (yield mon.sink.ready)
    yield mon.sink.valid.eq(0)
    yield mon.blank.eq(0)
    yield

def send_beat_status(mon, data, blank=0):
    """Like send_beat, but return the (full, overflow) combinationally sampled on the handshake."""
    yield mon.sink.valid.eq(1)
    yield mon.sink.data.eq(data)
    yield mon.blank.eq(blank)
    yield
    assert (yield mon.sink.ready)
    status = ((yield mon.full), (yield mon.overflow))
    yield mon.sink.valid.eq(0)
    yield mon.blank.eq(0)
    yield
    return status

def collect(mon, events, overflows):
    """Sample the observation endpoint / overflow once, after a clock edge."""
    if (yield mon.event.valid):
        events.append(((yield mon.event.kind), (yield mon.event.data)))
    if (yield mon.overflow):
        overflows.append(1)

def idle(mon, cycles, events, overflows):
    for _ in range(cycles):
        yield
        yield from collect(mon, events, overflows)

def run_case(mon, body, drain=True, idle_cycles=10):
    events, overflows = [], []
    def generator():
        yield mon.source.ready.eq(1)
        yield mon.event.ready.eq(1 if drain else 0)
        yield from body(mon, events, overflows)
        yield from idle(mon, idle_cycles, events, overflows)
    run_simulation(_wrap(mon), generator())
    return events, overflows

def _wrap(mon):
    top = LiteXModule()
    top.mon = mon
    return top

# Test Activity Monitor ----------------------------------------------------------------------------

class TestActivityMonitor(unittest.TestCase):
    def test_data_path_passthrough_no_extra_beat(self):
        # Local normal data goes through unchanged with a same-cycle, combinational handshake.
        mon = ActivityMonitor(data_width=8)
        seen = []
        def generator():
            yield mon.source.ready.eq(1)
            for value in [0x11, 0x22, 0x33]:
                yield mon.sink.valid.eq(1)
                yield mon.sink.data.eq(value)
                yield
                self.assertEqual((yield mon.sink.ready), 1)   # No extra pipeline beat.
                self.assertEqual((yield mon.source.valid), 1)
                self.assertEqual((yield mon.source.data), value)
                seen.append((yield mon.source.data))
                yield mon.sink.valid.eq(0)
                yield
        run_simulation(_wrap(mon), generator())
        self.assertEqual(seen, [0x11, 0x22, 0x33])

    def test_disabled_observation_reports_none(self):
        # Observation off: every beat is NONE even though the activity input toggles.
        mon = ActivityMonitor(data_width=8)
        def body(m, events, overflows):
            yield m.observe.eq(0)
            for value in [1, 2, 3]:
                yield m.activity.eq(value & 1)
                yield from send_beat(m, value)
                yield from collect(m, events, overflows)
        events, overflows = run_case(mon, body)
        self.assertEqual([k for k, _ in events], [ACTIVITY_NONE] * 3)
        self.assertEqual(overflows, [])

    def test_normal_data_reported_as_data(self):
        # Observation on, no out-of-band edge: legitimate traffic is DATA with its value.
        mon = ActivityMonitor(data_width=8)
        def body(m, events, overflows):
            yield m.observe.eq(1)
            yield m.activity.eq(0)
            for _ in range(2):
                yield
            for value in [0x5, 0x6, 0x7]:
                yield from send_beat(m, value)
                yield from collect(m, events, overflows)
        events, _ = run_case(mon, body)
        self.assertEqual(events,
            [(ACTIVITY_DATA, 0x5), (ACTIVITY_DATA, 0x6), (ACTIVITY_DATA, 0x7)])

    def test_constant_idle_is_not_an_event(self):
        # A fixed idle level never creates an OOB event: only a real edge does.
        mon = ActivityMonitor(data_width=8)
        def body(m, events, overflows):
            yield m.observe.eq(1)
            yield m.activity.eq(0)
            for _ in range(4):
                yield
            yield from send_beat(m, 0x9)
            yield from collect(m, events, overflows)
        events, _ = run_case(mon, body)
        self.assertEqual(events, [(ACTIVITY_DATA, 0x9)])

    def test_oob_edge_reported_within_two_beats(self):
        # A real out-of-band edge is reported as OOB (independent status), then traffic resumes.
        mon = ActivityMonitor(data_width=8)
        def body(m, events, overflows):
            yield m.observe.eq(1)
            yield m.activity.eq(0)
            for _ in range(2):
                yield
            yield from send_beat(m, 0xA)        # DATA.
            yield from collect(m, events, overflows)
            yield m.activity.eq(1)             # Real edge between beats.
            for _ in range(3):
                yield
            yield from send_beat(m, 0xB)        # OOB (edge held, reported on the next beat).
            yield from collect(m, events, overflows)
            yield from send_beat(m, 0xC)        # Pending edge cleared: DATA.
            yield from collect(m, events, overflows)
        events, _ = run_case(mon, body)
        self.assertEqual([k for k, _ in events],
            [ACTIVITY_DATA, ACTIVITY_OOB, ACTIVITY_DATA])
        self.assertEqual(events[1], (ACTIVITY_OOB, 0xB))

    def test_blank_beat_is_none_and_not_duplicated(self):
        # An intentionally blank valid opportunity is NONE and does not reuse previous data.
        mon = ActivityMonitor(data_width=8)
        def body(m, events, overflows):
            yield m.observe.eq(1)
            yield m.activity.eq(0)
            for _ in range(2):
                yield
            yield from send_beat(m, 0x4)
            yield from collect(m, events, overflows)
            yield from send_beat(m, 0x0, blank=1)
            yield from collect(m, events, overflows)
            yield from send_beat(m, 0x8)
            yield from collect(m, events, overflows)
        events, _ = run_case(mon, body)
        self.assertEqual(events, [
            (ACTIVITY_DATA, 0x4),
            (ACTIVITY_NONE, 0x0),
            (ACTIVITY_DATA, 0x8),
        ])

    def test_config_switch_keeps_old_records_uses_new_scope(self):
        # Stored records keep their classification; new beats use the active scope, no stale reuse.
        mon = ActivityMonitor(data_width=8)
        def body(m, events, overflows):
            yield m.observe.eq(0)
            yield m.activity.eq(0)
            yield from send_beat(m, 0x1)            # NONE (disabled).
            yield from collect(m, events, overflows)
            yield m.observe.eq(1)
            yield m.activity.eq(1)                 # Edge while enabling.
            for _ in range(2):
                yield
            yield from send_beat(m, 0x2)            # OOB.
            yield from collect(m, events, overflows)
            yield m.activity.eq(0)                 # Another real edge.
            for _ in range(2):
                yield
            yield from send_beat(m, 0x3)            # OOB.
            yield from collect(m, events, overflows)
            yield from send_beat(m, 0x4)            # No pending edge: DATA.
            yield from collect(m, events, overflows)
        events, _ = run_case(mon, body)
        self.assertEqual([k for k, _ in events],
            [ACTIVITY_NONE, ACTIVITY_OOB, ACTIVITY_OOB, ACTIVITY_DATA])

    def test_full_fifo_exposes_real_status_without_corruption(self):
        # Fill the capacity without draining: full + overflow, stored records stay intact and the
        # data path keeps flowing.
        mon = ActivityMonitor(data_width=8, depth=4)
        overflow_at, full_seen, drained = [], [], []
        def generator():
            yield mon.observe.eq(1)
            yield mon.activity.eq(0)
            yield mon.event.ready.eq(0)   # Block the event FIFO.
            yield mon.source.ready.eq(1)  # Data path keeps flowing.
            for _ in range(2):
                yield
            for value in range(6):
                yield mon.sink.valid.eq(1)
                yield mon.sink.data.eq(0x10 + value)
                yield
                full_seen.append((yield mon.full))
                if (yield mon.overflow):
                    overflow_at.append(value)
                yield mon.sink.valid.eq(0)
                yield
            self.assertEqual((yield mon.fifo.level), 4)
            # Drain and confirm the four real records were not overwritten or zeroed.
            yield mon.event.ready.eq(1)
            for _ in range(12):
                yield
                if (yield mon.event.valid):
                    drained.append((yield mon.event.kind))
                if len(drained) == 4:
                    break
            self.assertEqual(drained, [ACTIVITY_DATA] * 4)
        run_simulation(_wrap(mon), generator())
        self.assertIn(1, full_seen)
        self.assertEqual(overflow_at, [4, 5])

    def test_controls_without_observation_keep_default_behaviour(self):
        # Activity/blank toggling while disabled must not change the data path or add OOB events.
        mon = ActivityMonitor(data_width=8)
        seen, events = [], []
        def generator():
            yield mon.observe.eq(0)
            yield mon.source.ready.eq(1)
            yield mon.event.ready.eq(1)
            for value in [0x21, 0x22, 0x23]:
                yield mon.activity.eq(value & 1)
                yield mon.blank.eq(1)
                yield mon.sink.valid.eq(1)
                yield mon.sink.data.eq(value)
                yield
                seen.append(((yield mon.source.valid), (yield mon.source.data)))
                if (yield mon.event.valid):
                    events.append((yield mon.event.kind))
                yield mon.sink.valid.eq(0)
                yield mon.blank.eq(0)
            for _ in range(8):
                yield
                if (yield mon.event.valid):
                    events.append((yield mon.event.kind))
        run_simulation(_wrap(mon), generator())
        self.assertEqual(seen, [(1, 0x21), (1, 0x22), (1, 0x23)])
        self.assertEqual(events, [ACTIVITY_NONE] * 3)

    def test_fifo_recovers_after_drain(self):
        # After overflowing, draining the FIFO restores writability and clears full/overflow.
        mon = ActivityMonitor(data_width=8, depth=2)
        stored, status = [], []
        def generator():
            yield mon.observe.eq(1)
            yield mon.activity.eq(0)
            yield mon.source.ready.eq(1)
            yield mon.event.ready.eq(0)       # Block.
            for value in range(3):            # Two stored, third overflows.
                status.append((yield from send_beat_status(mon, value)))
            # Drain both records.
            yield mon.event.ready.eq(1)
            for _ in range(6):
                yield
                if (yield mon.event.valid):
                    stored.append((yield mon.event.kind))
            self.assertEqual((yield mon.full), 0)
            # New event accepted again after recovery: writability and level come back.
            pre_level = (yield mon.fifo.level)
            yield from send_beat(mon, 0x7F)
            post_level = (yield mon.fifo.level)
            self.assertEqual(pre_level, 0)
            self.assertEqual(post_level, 1)
        run_simulation(_wrap(mon), generator())
        self.assertEqual(stored, [ACTIVITY_DATA, ACTIVITY_DATA])
        self.assertIn((1, 1), status)          # Full + overflow really observed.

    def test_depth_one(self):
        # Minimal capacity still classifies every beat and reports full on the second stored item.
        mon = ActivityMonitor(data_width=8, depth=1)
        full_log, events = [], []
        def generator():
            yield mon.observe.eq(1)
            yield mon.activity.eq(0)
            yield mon.source.ready.eq(1)
            yield mon.event.ready.eq(0)
            full_log.append((yield from send_beat_status(mon, 0x1))[0])
            full_log.append((yield from send_beat_status(mon, 0x2))[0])
            yield mon.event.ready.eq(1)
            for _ in range(5):
                yield
                if (yield mon.event.valid):
                    events.append((yield mon.event.kind))
        run_simulation(_wrap(mon), generator())
        self.assertEqual(full_log, [0, 1])
        self.assertEqual(events, [ACTIVITY_DATA])  # First record preserved, second refused.


if __name__ == "__main__":
    unittest.main()
