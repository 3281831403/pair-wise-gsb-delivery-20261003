"""Coarse/fine timestamp merge recorder.

A coarse rolling timer and a fine edge-captured position are sampled in the
same clock domain. Each acquisition edge must be paired with the coarse value
that was live *at the moment of capture*, and the resulting measurement record
has to survive a slow downstream reader without being overwritten.

The design is a small fixed-depth FIFO:

* The coarse timer and fine position are latched on the same clock edge, so a
  record can never mix a new coarse time with a stale fine position.
* Pending records stay in the buffer until the consumer acknowledges them, a
  backlogged reader can no longer clobber an observation that was not drained.
* Acceptance is observable through ``inReady``/``inAccept``: when the buffer is
  full a new observation is refused instead of silently dropped.
* Records are delivered strictly in capture order (FIFO), which keeps the
  ordering correct across a coarse-timer wrap without comparing timer values.
* Two records sharing a coarse time but carrying different fine positions are
  both stored; nothing dedupes on the timestamp value.

The design is fully synchronous, processes at most one capture per clock and
contains no latches.
"""

from gateforge.dsl import _else, _elseif, _if, always, const, initial, namespace, reg, wire


def TimestampRecorder(
    coarseWidth: int = 8,
    fineWidth: int = 8,
    depth: int = 4,
):
    """Synchronous coarse/fine timestamp recorder with a fixed-depth FIFO.

    :param coarseWidth: Bit width of the rolling coarse timer port.
    :param fineWidth: Bit width of the fine edge position port.
    :param depth: FIFO depth, must be a positive power of two.
    """

    if depth <= 0 or (depth & (depth - 1)) != 0:
        raise ValueError("depth must be a positive power of two")

    pointerWidth = depth.bit_length()
    lastSlot = depth - 1

    with namespace("TS"):
        clk = wire("CLK").input.port
        inValid = wire("IN_VALID").input.port
        coarseIn = wire("COARSE_IN", coarseWidth).input.port
        fineIn = wire("FINE_IN", fineWidth).input.port
        outReady = wire("OUT_READY").input.port

        inReady = wire("IN_READY").output.port
        inAccept = wire("IN_ACCEPT").output.port
        outValid = wire("OUT_VALID").output.port
        full = wire("FULL").output.port
        empty = wire("EMPTY").output.port
        level = reg("LEVEL", pointerWidth).output.port
        coarseOut = wire("COARSE_OUT", coarseWidth).output.port
        fineOut = wire("FINE_OUT", fineWidth).output.port

        writePtr = reg("WRITE_PTR", pointerWidth)
        readPtr = reg("READ_PTR", pointerWidth)
        coarseMem = reg("COARSE_MEM", coarseWidth).array(depth)
        fineMem = reg("FINE_MEM", fineWidth).array(depth)

        # Occupancy is the single source of truth for the observable boundary:
        # empty at zero, full when every slot is occupied.
        empty <<= level == const(0, pointerWidth)
        full <<= level == const(depth, pointerWidth)
        inReady <<= ~full
        outValid <<= ~empty

        # A read in the same cycle frees a slot, so a full FIFO can still take
        # one new observation while it drains: sustained throughput is one
        # record per clock with no stalls around the full boundary.
        doRead = outReady & ~empty
        doWrite = inValid & (~full | doRead)
        inAccept <<= doWrite

        # Deterministic power-up state, also emitted as a synthesisable initial
        # value rather than an inferred latch.
        with initial():
            writePtr <<= const(0, pointerWidth)
            readPtr <<= const(0, pointerWidth)
            level <<= const(0, pointerWidth)

        with always(clk.posedge):
            with _if(doWrite):
                # Coarse and fine are committed together from the same sampled
                # inputs, so they always describe the same acquisition instant.
                coarseMem[writePtr] <<= coarseIn
                fineMem[writePtr] <<= fineIn
                with _if(writePtr == const(lastSlot, pointerWidth)):
                    writePtr <<= const(0, pointerWidth)
                with _else():
                    writePtr <<= writePtr + 1

            with _if(doRead):
                with _if(readPtr == const(lastSlot, pointerWidth)):
                    readPtr <<= const(0, pointerWidth)
                with _else():
                    readPtr <<= readPtr + 1

            # One capture per clock max; simultaneous write+read keeps level.
            with _if(doWrite & ~doRead):
                level <<= level + 1
            with _elseif(~doWrite & doRead):
                level <<= level - 1

        # Head record stays stable while it waits for acknowledgement.
        coarseOut <<= coarseMem[readPtr]
        fineOut <<= fineMem[readPtr]
