#
# This file is part of LiteICLink.
#
# Copyright (c) 2026 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

from migen import *

from litex.gen import *
from litex.soc.interconnect import stream

# Activity Monitor ---------------------------------------------------------------------------------

# Record kinds reported on the observation endpoint.
ACTIVITY_DATA = 0b00 # Legitimate traffic: a non-blank valid beat carrying data.
ACTIVITY_OOB  = 0b01 # Out-of-band activity: an observed edge on the activity input.
ACTIVITY_NONE = 0b10 # No observation in the current configuration.

# Event FIFO ---------------------------------------------------------------------------------------

class EventFIFO(LiteXModule):
    """Small finite-capacity FIFO built from registers (no inferred memory, no latch).

    First-word-fall-through behaviour: `source` presents the oldest stored record combinationally.
    `sink.ready` gives the real capacity status; a write while full is refused instead of
    overwriting a stored record. Each slot has its own valid flag, so a simultaneous push and pop
    never collide on the same storage element.
    """
    def __init__(self, data_width, depth):
        assert depth >= 1
        self.sink   = sink   = stream.Endpoint([("kind", 2), ("data", data_width)])
        self.source = source = stream.Endpoint([("kind", 2), ("data", data_width)])
        self.depth  = depth

        # # #

        level   = Signal(max=depth + 1)
        # A single-slot FIFO needs no running pointer: the only slot is always index 0.
        produce = Signal(max=max(2, depth))
        consume = Signal(max=max(2, depth))
        storage = Array(Signal(2 + data_width, reset_less=True) for _ in range(depth))
        valids  = Array(Signal() for _ in range(depth))

        do_write = Signal()
        do_read  = Signal()
        self.comb += [
            # Status (combinational, fully assigned).
            sink.ready.eq(level < depth),
            source.valid.eq(valids[consume]),
            do_write.eq(sink.valid & sink.ready),
            do_read.eq(source.valid & source.ready),
            # Fall-through output from the oldest occupied slot.
            source.data.eq(storage[consume][2:]),
            source.kind.eq(storage[consume][:2]),
        ]

        # Per-slot push/pop: the write slot and read slot only coincide when the FIFO is empty, in
        # which case there is no stored record to corrupt.
        cases_wr = {}
        cases_rd = {}
        for i in range(depth):
            cases_wr[i] = [
                storage[i].eq(Cat(sink.kind, sink.data)),
                valids[i].eq(1),
            ]
            cases_rd[i] = valids[i].eq(0)
        self.sync += [
            # Pop first (clears the head slot valid flag).
            If(do_read,
                Case(consume, cases_rd),
            ),
            # Push then (fills the next free slot; harmless if it is the same empty slot).
            If(do_write,
                Case(produce, cases_wr),
                If(produce == (depth - 1),
                    produce.eq(0),
                ).Else(
                    produce.eq(produce + 1),
                ),
            ),
            If(do_read,
                If(consume == (depth - 1),
                    consume.eq(0),
                ).Else(
                    consume.eq(consume + 1),
                ),
            ),
            # Level, including the simultaneous push+pop case (level unchanged).
            If(do_write & ~do_read,
                level.eq(level + 1),
            ).Elif(do_read & ~do_write,
                level.eq(level - 1),
            ),
        ]
        self.level = level

class ActivityMonitor(LiteXModule):
    """Stream activity monitor with an optional observation mode.

    The data stream (`sink` -> `source`) is always forwarded combinationally, with no extra pipeline
    beat and no behaviour change when observation is disabled. On every accepted valid beat the
    monitor records exactly one event into a finite-capacity FIFO and exposes it on `event`:

      - `ACTIVITY_DATA`: legitimate traffic, a non-blank valid beat.
      - `ACTIVITY_OOB`:  an out-of-band activity edge really observed on `activity` since the last
                         accepted beat (an edge is a change between two samples, never a constant
                         idle level).
      - `ACTIVITY_NONE`: no observation: observation is disabled, or the beat is intentionally blank.

    Out-of-band activity is reported on its own, independently of the data, at most two valid
    interface beats after it happened. When the FIFO reaches its capacity, `full`/`overflow` give a
    real status instead of corrupting an existing record.
    """
    def __init__(self, data_width=32, depth=4):
        assert depth >= 1

        # Data stream (combinational pass-through, no extra beat).
        self.sink   = sink   = stream.Endpoint([("data", data_width)])
        self.source = source = stream.Endpoint([("data", data_width)])

        # Controls.
        self.observe  = observe  = Signal() # Observation mode enabled.
        self.activity = activity = Signal() # Out-of-band activity input (sampled each cycle).
        self.blank    = blank    = Signal() # Current valid beat is intentionally blank.

        # Observation output (finite-capacity event FIFO).
        self.event = event = stream.Endpoint([("kind", 2), ("data", data_width)])

        # Independent real status.
        self.full     = Signal() # FIFO at capacity.
        self.overflow = Signal() # Pulse: an event could not be stored (FIFO was full).

        # # #

        # Data path: always identical, observation only reads it (no gating).
        self.comb += sink.connect(source)

        # Activity edge detection (register-based, never inferred as a latch).
        activity_d = Signal()
        oob_pulse  = Signal()
        self.comb += oob_pulse.eq(activity != activity_d)
        self.sync += activity_d.eq(activity)

        # Hold an observed out-of-band edge until the next accepted beat reports it.
        oob_pending = Signal()

        # Event classification for the current beat (fully assigned in every branch).
        accepted   = Signal()
        event_kind = Signal(2)
        event_fire = Signal()
        self.comb += [
            accepted.eq(sink.valid & sink.ready),
            If(~observe,
                event_kind.eq(ACTIVITY_NONE),
            ).Elif(blank,
                event_kind.eq(ACTIVITY_NONE),
            ).Elif(oob_pending,
                event_kind.eq(ACTIVITY_OOB),
            ).Else(
                event_kind.eq(ACTIVITY_DATA),
            ),
        ]

        # Finite-capacity storage (register-based, no inferred memory).
        self.fifo = fifo = EventFIFO(data_width=data_width, depth=depth)
        self.comb += [
            fifo.sink.valid.eq(accepted),
            fifo.sink.kind.eq(event_kind),
            fifo.sink.data.eq(sink.data),
            fifo.source.connect(event),
            self.full.eq(~fifo.sink.ready),
        ]

        # An event is really stored only when the FIFO accepts it. A full FIFO never overwrites nor
        # clears a previous record: it raises an independent overflow status.
        self.comb += [
            event_fire.eq(accepted & fifo.sink.ready),
            self.overflow.eq(accepted & ~fifo.sink.ready),
        ]

        self.sync += [
            # Keep the pending edge until reported; clear only when the reporting beat is stored.
            If(oob_pulse,
                oob_pending.eq(1),
            ).Elif(event_fire & (event_kind == ACTIVITY_OOB),
                oob_pending.eq(0),
            ),
        ]
