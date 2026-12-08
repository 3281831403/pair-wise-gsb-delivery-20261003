#
# This file is part of LiteSPI.
#
# Copyright (c) 2026 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

import unittest

from migen import *
from migen.sim import run_simulation

from litespi.core.master import LiteSPIMaster


# Helpers ------------------------------------------------------------------------------------------

def _push_rx(dut, data):
    """Drive one received word on the master sink until it is captured and readable.

    The depth-1 FIFO (a PipeValid) registers a handshake: the word is presented on the FIFO
    output the cycle after sink.ready is observed. Returns with sink.valid deasserted and the
    word available on the read port.
    """
    yield dut.sink.valid.eq(1)
    yield dut.sink.data.eq(data)
    while not (yield dut.sink.ready):
        yield
    # Handshake happens this cycle: deassert valid so the producer does not keep presenting into
    # the now-full FIFO (which would look like an overrun). The word is readable one cycle later.
    yield
    yield dut.sink.valid.eq(0)
    while not (yield dut.rx_fifo.source.valid):
        yield


def _pop_rx(dut):
    """Software read of rxtx: pulse the read strobe and return the popped word.

    Consumes the one-cycle pop latency; the slot is empty on return unless another producer
    immediately refills it.
    """
    yield dut._rxtx.we.eq(1)
    value = yield dut._rxtx.w
    yield
    yield dut._rxtx.we.eq(0)
    return value


def _wait_empty(dut):
    """Wait until the RX FIFO output no longer holds a word (one pop latency cycle)."""
    while (yield dut.rx_fifo.source.valid):
        yield


class _MasterTop(Module):
    """Wrap the master in a sys clock domain so sys_rst can be driven in simulation."""
    def __init__(self, depth=1, with_irq=False):
        self.clock_domains.cd_sys = ClockDomain("sys")
        self.submodules.master = LiteSPIMaster(
            rx_fifo_depth = depth,
            tx_fifo_depth = 1,
            with_irq      = with_irq,
        )

def _status(dut):
    return (
        (yield dut._status.fields.tx_ready),
        (yield dut._status.fields.rx_ready),
        (yield dut._status.fields.rx_full),
        (yield dut._status.fields.rx_overrun),
    )


class TestSPIMasterRX(unittest.TestCase):
    def _harness(self, depth=1, with_irq=False):
        top = _MasterTop(depth=depth, with_irq=with_irq)
        return top, top.master

    # Single transfer: ordinary register access behavior is unchanged.
    def test_single_read_pop(self):
        top, dut = self._harness()
        log = []

        def generator():
            self.assertEqual((yield from _status(dut)), (1, 0, 0, 0))
            yield from _push_rx(dut, 0xAABBCCDD)
            self.assertEqual((yield from _status(dut)), (1, 1, 1, 0))
            value = yield from _pop_rx(dut)
            log.append(value)
            yield from _wait_empty(dut)
            self.assertEqual((yield from _status(dut)), (1, 0, 0, 0))

        run_simulation(top, generator())
        self.assertEqual(log, [0xAABBCCDD])

    # RX depth 1: two back-to-back responses. The first real word must never be silently
    # overwritten; the second is held behind the stop-and-wait backpressure boundary.
    def test_depth1_two_responses_stop_and_wait(self):
        top, dut = self._harness(depth=1)
        reads = []
        held  = []

        def generator():
            yield from _push_rx(dut, 0x11111111)

            # A well-behaved producer presents the second response and waits on the backpressure.
            yield dut.sink.valid.eq(1)
            yield dut.sink.data.eq(0x22222222)
            for _ in range(4):
                self.assertEqual((yield dut.sink.ready), 0)
                self.assertEqual((yield dut._status.fields.rx_full), 1)
                self.assertEqual((yield dut._status.fields.rx_ready), 1)
                held.append((yield dut._rxtx.w))
                yield
            # The capacity boundary is reported once while the second response waits.
            self.assertEqual((yield dut._status.fields.rx_overrun), 1)

            # No spurious readable word: the held second response has not entered the FIFO.
            self.assertTrue(all(v == 0x11111111 for v in held))

            # Pop the first response; the slot frees and the waiting second word flows in.
            reads.append((yield from _pop_rx(dut)))
            # The waiting word is accepted the cycle the slot frees; release valid right after the
            # handshake so it is never presented into the again-full FIFO (no overrun).
            while not (yield dut.sink.ready):
                yield
            yield
            yield dut.sink.valid.eq(0)
            yield
            while not (yield dut._status.fields.rx_full):
                yield
            self.assertEqual((yield dut._status.fields.rx_ready), 1)
            self.assertEqual((yield dut._status.fields.rx_overrun), 1)
            reads.append((yield from _pop_rx(dut)))
            yield from _wait_empty(dut)
            # Clearing the boundary flag restores the all-zero idle status.
            yield dut._rx_overrun.re.eq(1)
            yield
            yield dut._rx_overrun.re.eq(0)
            yield
            self.assertEqual((yield from _status(dut)), (1, 0, 0, 0))

        run_simulation(top, generator())
        self.assertEqual(reads, [0x11111111, 0x22222222])

    # The second transaction completes exactly as software reads the first response: the marker of
    # the newly available word must not be lost.
    def test_second_completes_on_first_pop(self):
        top, dut = self._harness(depth=1)
        reads = []

        def generator():
            yield from _push_rx(dut, 0x01010101)

            # Second word waits behind the backpressure boundary.
            yield dut.sink.valid.eq(1)
            yield dut.sink.data.eq(0x02020202)
            while (yield dut.sink.ready):
                yield
            self.assertEqual((yield dut.sink.ready), 0)

            # Pop the first word: the freed slot lets the waiting second word complete next cycle.
            yield dut._rxtx.we.eq(1)
            first = yield dut._rxtx.w
            yield
            yield dut._rxtx.we.eq(0)
            reads.append(first)
            # Wait for the waiting word to be accepted into the freed slot, then release valid.
            while not (yield dut.sink.ready):
                yield
            yield
            yield dut.sink.valid.eq(0)
            while not (yield dut._status.fields.rx_ready):
                yield
            # The second word is latched into the freed slot rather than dropped.
            self.assertEqual((yield dut._status.fields.rx_ready), 1)
            self.assertEqual((yield dut._status.fields.rx_overrun), 0)
            reads.append((yield from _pop_rx(dut)))
            yield from _wait_empty(dut)
            self.assertEqual((yield dut._status.fields.rx_ready), 0)

        run_simulation(top, generator())
        self.assertEqual(reads, [0x01010101, 0x02020202])

    # A response presented at a full RX FIFO (the producer is forced to stop-and-wait) latches the
    # capacity boundary once. The held word is never overwritten and, after a pop, the waiting word
    # is captured correctly.
    def test_overrun_is_sticky_and_cleared_by_software(self):
        top, dut = self._harness(depth=1)
        reads = []

        def generator():
            yield from _push_rx(dut, 0xAAAA0000)

            # Second response reaches the full FIFO: the boundary event latches on the first
            # waiting cycle and stays asserted while the transaction keeps stalling.
            yield dut.sink.valid.eq(1)
            yield dut.sink.data.eq(0xBBBB0000)
            for _ in range(3):
                self.assertEqual((yield dut.sink.ready), 0)
                yield
            self.assertEqual((yield dut._status.fields.rx_overrun), 1)

            # The held (first) word is still the readable one; no silent overwrite.
            self.assertEqual((yield dut._rxtx.w), 0xAAAA0000)

            # Pop the first word: the freed slot accepts the waiting second word at the boundary.
            reads.append((yield from _pop_rx(dut)))
            while not (yield dut.sink.ready):
                yield
            yield
            yield dut.sink.valid.eq(0)
            while not (yield dut._status.fields.rx_full):
                yield
            # The boundary flag is still set; the new word is now the readable one.
            self.assertEqual((yield dut._status.fields.rx_overrun), 1)
            reads.append((yield dut._rxtx.w))
            self.assertEqual(reads, [0xAAAA0000, 0xBBBB0000])

            # Write-1-to-clear through the dedicated overrun clear CSR.
            yield dut._rx_overrun.re.eq(1)
            yield
            yield dut._rx_overrun.re.eq(0)
            yield
            self.assertEqual((yield dut._status.fields.rx_overrun), 0)
            # It stays clear once the write strobe is gone.
            yield
            self.assertEqual((yield dut._status.fields.rx_overrun), 0)

        run_simulation(top, generator())

    # No completion marker survives a reset; the next request works with the original timing.
    def test_reset_clears_state_then_works_again(self):
        top, dut = self._harness(depth=1)

        def generator():
            yield from _push_rx(dut, 0xDEADBEEF)
            self.assertEqual((yield dut._status.fields.rx_full), 1)
            yield dut.sink.valid.eq(1)
            yield dut.sink.data.eq(0xCAFEBABE)
            while not (yield dut._status.fields.rx_overrun):
                yield
            yield dut.sink.valid.eq(0)
            for _ in range(2):
                yield
            self.assertEqual((yield dut._status.fields.rx_overrun), 1)

            # Reset: every completion marker is gone.
            yield top.cd_sys.rst.eq(1)
            for _ in range(3):
                yield
            yield top.cd_sys.rst.eq(0)
            for _ in range(2):
                yield
            self.assertEqual((yield from _status(dut)), (1, 0, 0, 0))

            # Next valid request follows the ordinary sequence.
            yield from _push_rx(dut, 0x12345678)
            self.assertEqual((yield from _pop_rx(dut)), 0x12345678)
            yield from _wait_empty(dut)
            self.assertEqual((yield dut._status.fields.rx_overrun), 0)

        run_simulation(top, generator())

    # rx_ready only ever indicates a word actually captured in the declared FIFO: while full, the
    # waiting response must not appear readable before software makes room.
    def test_no_phantom_readable_word_while_full(self):
        top, dut = self._harness(depth=1)

        def generator():
            yield from _push_rx(dut, 0x0F0F0F0F)
            yield dut.sink.valid.eq(1)
            yield dut.sink.data.eq(0xF0F0F0F0)
            for _ in range(3):
                self.assertEqual((yield dut._status.fields.rx_ready), 1)
                self.assertEqual((yield dut._rxtx.w), 0x0F0F0F0F)
                yield
            yield dut.sink.valid.eq(0)

        run_simulation(top, generator())

    # With IRQ, the rising-edge rx_ready event fires for each newly captured word. After software
    # drains the FIFO, the next response raises a fresh edge event rather than losing the marker.
    def test_irq_event_per_captured_word(self):
        top, dut = self._harness(depth=1, with_irq=True)
        events = []

        def generator():
            yield from _push_rx(dut, 0x11110000)
            yield
            events.append((yield dut.ev.rx_ready.pending))
            yield dut.ev.pending.re.eq(1)
            yield dut.ev.pending.r.eq(1)
            yield
            yield dut.ev.pending.re.eq(0)
            yield
            self.assertEqual((yield dut.ev.rx_ready.pending), 0)

            # Drain the FIFO completely, then a second distinct response arrives.
            first = yield from _pop_rx(dut)
            self.assertEqual(first, 0x11110000)
            yield from _wait_empty(dut)
            yield
            self.assertEqual((yield dut.ev.rx_ready.pending), 0)

            yield from _push_rx(dut, 0x22220000)
            yield
            events.append((yield dut.ev.rx_ready.pending))
            self.assertEqual((yield from _pop_rx(dut)), 0x22220000)

        run_simulation(top, generator())
        self.assertEqual(events, [1, 1])

    # Acceptance: RX depth 1, two readable requests back-to-back. Software may either read the
    # results first or clear the boundary event first; both orders must return both words in order
    # with the capacity flag behaving identically.
    def test_two_requests_read_first_vs_clear_first(self):
        def _run(clear_first):
            top, dut = self._harness(depth=1)
            reads = []

            def generator():
                yield from _push_rx(dut, 0xAAAA1111)
                # Second request stalls at the capacity boundary.
                yield dut.sink.valid.eq(1)
                yield dut.sink.data.eq(0xBBBB2222)
                while not (yield dut._status.fields.rx_full):
                    yield
                while not (yield dut._status.fields.rx_overrun):
                    yield

                if clear_first:
                    # Clear the boundary event before touching the data.
                    yield dut._rx_overrun.re.eq(1)
                    yield
                    yield dut._rx_overrun.re.eq(0)
                    yield
                    self.assertEqual((yield dut._status.fields.rx_overrun), 0)

                # First real data is still the first word, never silently overwritten.
                reads.append((yield from _pop_rx(dut)))

                if not clear_first:
                    # Read-first order: the flag is still present until explicitly cleared.
                    self.assertEqual((yield dut._status.fields.rx_overrun), 1)

                # Complete the handoff of the waiting second word and pop it.
                while not (yield dut.sink.ready):
                    yield
                yield
                yield dut.sink.valid.eq(0)
                while not (yield dut._status.fields.rx_ready):
                    yield
                reads.append((yield from _pop_rx(dut)))
                yield from _wait_empty(dut)

            run_simulation(top, generator())
            return reads

        self.assertEqual(_run(clear_first=False), [0xAAAA1111, 0xBBBB2222])
        self.assertEqual(_run(clear_first=True),  [0xAAAA1111, 0xBBBB2222])

    # Throughput: with no RX stall (software drains each word before the next arrives) the two
    # transfers back-to-back take fewer cycles than when the second response must stop-and-wait on
    # the full depth-1 RX FIFO. Both paths deliver the same two words; the stall only adds latency.
    def test_stall_reduces_throughput_but_keeps_data(self):
        def _run(stall):
            top, dut = self._harness(depth=1)
            cycles = {"n": 0}
            reads = []

            def generator():
                yield from _push_rx(dut, 0x01020304)
                if stall:
                    # Hold the second response at the full FIFO for several stall cycles.
                    yield dut.sink.valid.eq(1)
                    yield dut.sink.data.eq(0x05060708)
                    for _ in range(6):
                        self.assertEqual((yield dut.sink.ready), 0)
                        yield
                    reads.append((yield from _pop_rx(dut)))
                    while not (yield dut.sink.ready):
                        yield
                    yield
                    yield dut.sink.valid.eq(0)
                    while not (yield dut._status.fields.rx_ready):
                        yield
                    reads.append((yield from _pop_rx(dut)))
                else:
                    reads.append((yield from _pop_rx(dut)))
                    yield from _wait_empty(dut)
                    yield from _push_rx(dut, 0x05060708)
                    reads.append((yield from _pop_rx(dut)))
                yield from _wait_empty(dut)

            def counter():
                yield "passive"
                while True:
                    cycles["n"] += 1
                    yield

            run_simulation(top, [generator(), counter()])
            return cycles["n"], reads

        stall_cycles, stall_reads = _run(stall=True)
        fast_cycles, fast_reads   = _run(stall=False)
        self.assertEqual(stall_reads, [0x01020304, 0x05060708])
        self.assertEqual(fast_reads,  [0x01020304, 0x05060708])
        self.assertGreater(stall_cycles, fast_cycles)


if __name__ == "__main__":
    unittest.main()
