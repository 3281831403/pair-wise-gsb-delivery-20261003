#
# This file is part of LiteICLink.
#
# Copyright (c) 2026 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

from migen import *

from litex.gen import *

from litex.soc.interconnect import stream

# TX Gate ------------------------------------------------------------------------------------------

class TXGate(LiteXModule):
    """Bounded, register-based TX stream gate with a transmit inhibit.

    A line test can temporarily forbid new traffic symbols (``inhibit``): the gate then drives the
    physical output to the idle value while keeping the already accepted symbols in order. Symbols
    accepted before the inhibit are held in front of symbols accepted during it, so an identical
    symbol reappearing at the same position is never confused with a symbol already transmitted.

    - ``inhibit``  : forbid new physical transmissions (the output is driven to the idle value).
    - ``idle``     : value presented on ``source.data`` while nothing is transmitted.
    - ``sink``     : incoming traffic (back-pressured when the capacity is reached).
    - ``source``   : physical output, always valid (idle when no symbol is transmitted).
    - ``full``     : independent status, asserted when the in-flight capacity is reached.
    - ``level``    : number of symbols currently held (0..depth).

    The storage is a register file of ``depth`` slots with head/tail pointers (no RAM, so the
    synthesized result has no inferred latch): a symbol is written to the tail and read from the
    head in order. A simultaneous read+write is supported, including on a full queue (the new
    symbol then fills the head slot freed by the read), so resume sustains one symbol per cycle
    without a bubble. At most two ``inhibit`` cycles are needed to stop the output (the symbol
    leaving on the inhibit edge and the next one).
    """
    def __init__(self, layout, depth=4, idle=0):
        assert depth >= 1
        self.inhibit = Signal()
        self.idle    = Signal() if not isinstance(idle, int) else Signal(reset=idle)
        self.sink    = sink   = stream.Endpoint(layout)
        self.source  = source = stream.Endpoint(layout)
        self.full    = Signal()
        self.level   = Signal(max=depth + 1)

        # # #

        # Register file: one register per in-flight symbol (no RAM, no inferred latch).
        storage = [Record(source.description.get_full_layout(), name_override=f"slot{i}")
                   for i in range(depth)]
        head  = Signal(max=max(2, depth))  # Next slot to transmit.
        tail  = Signal(max=max(2, depth))  # Next free slot to write.
        count = Signal(max=depth + 1)      # Occupancy.

        empty = Signal()
        self.comb += [
            empty.eq(count == 0),
            self.full.eq(count == depth),
            self.level.eq(count),
        ]

        # A symbol leaves the head when one is available, the inhibit is off and the output accepts.
        do_read = Signal()
        self.comb += do_read.eq(~empty & ~self.inhibit & source.ready)

        # Back-pressure: admit only while a slot is free (a slot freed this cycle by a read counts
        # as free); held symbols are never overwritten and an empty valid slot is not consumed.
        self.comb += sink.ready.eq(~self.full | do_read)
        do_write = Signal()
        self.comb += do_write.eq(sink.valid & sink.ready)

        # Write slot: on a full queue with a simultaneous read+write, head == tail point at the
        # slot being vacated, so write the freed head; on a non-full queue the free slot is the tail.
        write_index = Signal(max=max(2, depth))
        self.comb += [
            If(self.full & do_read,
                write_index.eq(head)
            ).Else(
                write_index.eq(tail)
            ),
        ]

        # Output: head symbol when transmitting, the idle value otherwise (always valid).
        head_payload = Record(source.payload.layout)
        head_param   = Record(source.param.layout)
        self.comb += [
            Case(head, {i: [
                head_payload.eq(storage[i].payload),
                head_param.eq(storage[i].param),
            ] for i in range(depth)}),
            source.valid.eq(1),
            If(~empty & ~self.inhibit,
                source.payload.eq(head_payload),
                source.param.eq(head_param),
            ).Else(
                source.data.eq(self.idle)
            ),
        ]

        # Write the admitted symbol into the selected slot.
        for i in range(depth):
            self.sync += If(do_write & (write_index == i),
                storage[i].payload.eq(sink.payload),
                storage[i].param.eq(sink.param),
            )

        # Head/tail pointers (modulo depth) and occupancy. On a full simultaneous read+write both
        # pointers advance together (the written slot becomes the new tail) and count is unchanged.
        self.sync += [
            If(do_write,
                If(tail == depth - 1, tail.eq(0)).Else(tail.eq(tail + 1))
            ),
            If(do_read,
                If(head == depth - 1, head.eq(0)).Else(head.eq(head + 1))
            ),
            If(do_write & ~do_read,
                count.eq(count + 1)
            ).Elif(do_read & ~do_write,
                count.eq(count - 1)
            ),
        ]
