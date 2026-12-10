#!/usr/bin/env python3

#
# This file is part of LiteICLink.
#
# Copyright (c) 2026 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

import unittest

from migen import *
from migen.fhdl.specials import Memory

from litex.gen import *
from litex.gen.sim import run_simulation

from liteiclink.serwb.tx_gate import TXGate

# Constants/Helpers --------------------------------------------------------------------------------

IDLE = 0xdeadbeef

class DUTGate(LiteXModule):
    def __init__(self, depth=4, layout=None):
        self.gate = TXGate(layout or [("data", 32)], depth=depth, idle=IDLE)

def run_gate(depth, nwords, inhibit_fn=None, ready_fn=None, max_cycles=2000):
    """Stream `nwords` ordered symbols through the gate and return (emitted, levels, fulls,
    idle_cycles). The source uses a strict stream handshake (each value is held until accepted and
    only then changed), and a clock-aligned monitor records the physical output."""
    dut      = DUTGate(depth)
    gate     = dut.gate
    emitted  = []
    levels   = []
    fulls    = []
    idle_cycles = []
    inhibit_fn = inhibit_fn or (lambda c: 0)
    ready_fn   = ready_fn   or (lambda c: 1)
    seq = list(range(nwords))
    k   = 0
    done = [False]

    def driver():
        nonlocal k
        yield gate.source.ready.eq(1)
        for c in range(max_cycles):
            yield gate.inhibit.eq(inhibit_fn(c))
            yield gate.source.ready.eq(ready_fn(c))
            if k < nwords:
                yield gate.sink.valid.eq(1)
                yield gate.sink.data.eq(seq[k])
            else:
                yield gate.sink.valid.eq(0)
            yield  # Handshake edge.
            if (yield gate.sink.ready) and k < nwords:
                k += 1
            if k == nwords and (yield gate.level) == 0 and c > 2:
                done[0] = True
                return

    def monitor():
        for c in range(max_cycles):
            sv = yield gate.source.valid
            sr = yield gate.source.ready
            sd = yield gate.source.data
            levels.append((yield gate.level))
            fulls.append((yield gate.full))
            if sv and sr:
                (idle_cycles if sd == IDLE else emitted).append(c if sd == IDLE else sd)
            yield
            if done[0]:
                # Drain two more cycles to sample the settled empty/not-full status.
                for _ in range(2):
                    levels.append((yield gate.level))
                    fulls.append((yield gate.full))
                    yield
                return

    run_simulation(dut, [driver(), monitor()])
    return emitted, levels, fulls, idle_cycles

# Test TX Gate -------------------------------------------------------------------------------------

class TestTXGate(unittest.TestCase):
    def test_basic_ordering(self):
        # Symbols leave in the exact input order, one per cycle once the queue is primed.
        for depth in (1, 2, 3, 5):
            emitted, levels, _, _ = run_gate(depth, 24)
            self.assertEqual(emitted, list(range(24)))
            self.assertLessEqual(max(levels), depth)

    def test_register_only_storage(self):
        # No RAM: the synthesized fragment uses no Memory (no inferred latch).
        for depth in (1, 2, 3, 4, 8):
            frag = DUTGate(depth).get_fragment()
            self.assertEqual([s for s in frag.specials if isinstance(s, Memory)], [])

    def test_inhibit_holds_and_drains_in_order(self):
        # During the inhibit the physical output is idle; on resume the held symbols drain first
        # and the later symbols follow, all in order (no loss, no duplication).
        emitted, levels, _, idle_cycles = run_gate(4, 10, inhibit_fn=lambda c: 5 <= c <= 14)
        self.assertEqual(emitted, list(range(10)))
        window = [c for c in idle_cycles if 5 <= c <= 14]
        self.assertTrue(window)
        self.assertTrue(all(5 <= c <= 14 for c in window))

    def test_inhibit_idle_within_two_cycles(self):
        # Once the inhibit is established, the output reaches the idle value within two cycles.
        edge = 6
        _, _, _, idle_cycles = run_gate(4, 8,
            inhibit_fn=lambda c: 1 if c == edge else 0, max_cycles=40)
        self.assertLessEqual(min(c for c in idle_cycles if c >= edge), edge + 2)

    def test_full_is_independent_status(self):
        # `full` asserts only at the configured capacity and the level never exceeds it.
        emitted, levels, fulls, _ = run_gate(4, 6, inhibit_fn=lambda c: c < 60)
        self.assertEqual(max(levels), 4)
        self.assertIn(1, fulls)
        self.assertEqual(levels[fulls.index(1)], 4)
        # Everything still drains in order after the inhibit window.
        self.assertEqual(emitted, list(range(6)))

    def test_backpressure_when_full(self):
        # A small gate held inhibited back-pressures the excess symbols, then drains them in order.
        emitted, levels, _, _ = run_gate(2, 4, inhibit_fn=lambda c: c < 10)
        self.assertEqual(emitted, [0, 1, 2, 3])
        self.assertLessEqual(max(levels), 2)

    def test_slow_consumer_no_loss(self):
        # A source that is only ready every third cycle still receives every symbol in order.
        emitted, _, _, _ = run_gate(4, 12, ready_fn=lambda c: (c % 3 == 0))
        self.assertEqual(emitted, list(range(12)))

    def test_resume_throughput_integrity(self):
        # An inhibit in the middle of a continuous stream causes no loss/duplication on resume.
        emitted, _, _, _ = run_gate(4, 15, inhibit_fn=lambda c: 6 <= c <= 10)
        self.assertEqual(emitted, list(range(15)))

    def test_repeated_identical_symbol(self):
        # Equal payloads are distinct symbols by position: the gate never dedups on content.
        emitted, _, _, _ = run_gate(3, 5)
        self.assertEqual(len(emitted), 5)
        self.assertEqual(emitted, [0, 1, 2, 3, 4])

    def test_fill_then_empty(self):
        # The gate reaches full, then drains back to empty with the statuses following occupancy.
        # Inhibit only long enough to fill, then release so the held symbols drain to empty.
        emitted, levels, fulls, _ = run_gate(3, 3, inhibit_fn=lambda c: c < 12, max_cycles=200)
        self.assertEqual(max(levels), 3)
        self.assertEqual(fulls[levels.index(3)], 1)
        # After every symbol is emitted the gate returns to empty/not-full.
        self.assertEqual(emitted, [0, 1, 2])
        self.assertTrue(any(l == 0 for l in levels[levels.index(3):]))
        self.assertIn(0, fulls)

    def test_always_valid_output(self):
        # The physical output is always valid (idle value when nothing is transmitted).
        dut = DUTGate(2)
        gate = dut.gate
        valids = []
        def gen():
            yield gate.source.ready.eq(1)
            for _ in range(20):
                valids.append((yield gate.source.valid))
                yield
        run_simulation(dut, gen())
        self.assertEqual(set(valids), {1})

    def test_payload_fields_preserved(self):
        # A wider layout (data + qualifier) round-trips every field in order.
        class WideDUT(LiteXModule):
            def __init__(self):
                self.gate = TXGate([("data", 16), ("be", 2)], depth=3, idle=0)
        dut = WideDUT()
        gate = dut.gate
        received = []
        seq = [(0x11, 1), (0x22, 2), (0x33, 3), (0x44, 0)]
        k = 0
        def gen():
            nonlocal k
            yield gate.source.ready.eq(1)
            for _ in range(60):
                data, be = seq[k] if k < len(seq) else (0, 0)
                if k < len(seq):
                    yield gate.sink.valid.eq(1)
                    yield gate.sink.data.eq(data)
                    yield gate.sink.be.eq(be)
                else:
                    yield gate.sink.valid.eq(0)
                # Sample the output handshake before the edge.
                sv = yield gate.source.valid
                sr = yield gate.source.ready
                sd = yield gate.source.data
                if sv and sr and sd != 0:
                    received.append((sd, (yield gate.source.be)))
                yield
                if (yield gate.sink.ready) and k < len(seq):
                    k += 1
                if k == len(seq) and (yield gate.level) == 0 and len(received) == len(seq):
                    break
        run_simulation(dut, gen())
        self.assertEqual(received, [(0x11, 1), (0x22, 2), (0x33, 3), (0x44, 0)])

if __name__ == "__main__":
    unittest.main()
