"""Dual-channel edge event capture with per-channel retention FIFO.

Each channel samples an input line on the rising clock edge.  A *real* edge
is only accepted once the channel has left reset and seen a baseline sample:
the level change that happens while reset is being released never produces an
event.  Accepted events are stored, one record per edge, in a small fixed
retention FIFO whose depth matches the bandwidth of the physical port.

Design properties
-----------------
* Every real edge is reported exactly once; a line that stays at one value
  for many cycles can never trigger a second event.
* Reset release and a temporarily unavailable channel (``enable`` low) arm
  the sampler instead of creating an event.
* The two channels are independent: stalling one port never changes the
  visible state or the retained records of the other.
* Events that find the FIFO full get a dedicated, separately observable
  ``overflow`` flag instead of corrupting confirmed records.
* Wait/pause time is kept in counters, so longer waits do not grow control
  logic and never change the size or number of retained records.
* No latches: every registered signal is assigned on every clock branch.
"""

from myhdl import always, always_comb, block, concat, intbv, Signal


# Common physical port configurations: (retention depth, time stamp width).
PORT_CONFIGS = {
    "narrow": (8, 8),
    "wide": (16, 16),
}


def _ptr_width(depth):
    if depth <= 1 or (depth & (depth - 1)) != 0:
        raise ValueError("depth must be a power of two")
    width = 1
    while (1 << width) <= depth:
        width += 1
    return width


@block
def EventChannel(
    sig,
    enable,
    rd_ack,
    tick,
    clock,
    reset,
    event_stb,
    polarity,
    empty,
    full,
    overflow,
    record,
    depth=8,
    tick_width=8,
):
    """One independent edge capture channel with its retention FIFO.

    Ports
    -----
    sig:
        Sampled input line (1-bit bus so it can be packed into a record).
    enable:
        Channel available.  When low the channel is paused: sampling and
        FIFO writes stop, while retained records and the visible state are
        kept.
    rd_ack:
        Pop the head record.  Ignored when the FIFO is empty.
    tick:
        Free running time stamp supplied by the top level.
    clock, reset:
        Clock and synchronous active-high reset.
    event_stb:
        High for one cycle when an edge has been accepted this cycle.
    polarity:
        Level reached by the accepted edge, valid together with event_stb.
    empty, full:
        FIFO status flags.
    overflow:
        Sticky flag set when an edge could not be accepted because the FIFO
        was full.  Cleared by reset only.
    record:
        Head record: polarity bit (MSB) followed by the tick value.
    """

    record_width = 1 + tick_width
    ptr_width = _ptr_width(depth)

    sig_z1 = Signal(intbv(0)[1:])
    armed = Signal(bool(0))
    edge_pulse = Signal(bool(0))
    accept = Signal(bool(0))
    do_read = Signal(bool(0))

    index_width = max(1, ptr_width - 1)
    fill = Signal(intbv(0)[ptr_width:])
    wr_ptr = Signal(intbv(0)[index_width:])
    rd_ptr = Signal(intbv(0)[index_width:])
    memory = [Signal(intbv(0)[record_width:]) for _ in range(depth)]

    @always_comb
    def comb_logic():
        # Only an enabled, armed channel that actually changes level fires.
        edge_pulse.next = armed and enable and (sig != sig_z1)
        accept.next = edge_pulse and (fill < depth)
        do_read.next = rd_ack and (fill != 0)
        empty.next = fill == 0
        full.next = fill == depth
        record.next = memory[rd_ptr]

    @always(clock.posedge)
    def seq_logic():
        wrap_mask = intbv(depth - 1)[index_width:]
        if reset:
            sig_z1.next = sig
            armed.next = False
            fill.next = 0
            wr_ptr.next = 0
            rd_ptr.next = 0
            event_stb.next = False
            polarity.next = 0
            overflow.next = False
        else:
            event_stb.next = accept
            if accept:
                polarity.next = sig
            if not enable:
                # Paused: refresh the baseline so re-enabling cannot report a
                # stale edge, and keep every retained record untouched.
                armed.next = False
                sig_z1.next = sig
            else:
                sig_z1.next = sig
                if not armed:
                    # First sample of this round is a baseline, never an edge.
                    armed.next = True
                elif edge_pulse:
                    if fill < depth:
                        next_wr = intbv(0)[index_width:]
                        next_wr[:] = (wr_ptr + 1) & wrap_mask
                        memory[wr_ptr].next = concat(
                            sig, tick[tick_width:]
                        )
                        wr_ptr.next = next_wr
                    else:
                        overflow.next = True
            if do_read:
                next_rd = intbv(0)[index_width:]
                next_rd[:] = (rd_ptr + 1) & wrap_mask
                rd_ptr.next = next_rd
            next_fill = intbv(int(fill))[ptr_width:]
            if accept:
                next_fill += 1
            if do_read:
                next_fill -= 1
            fill.next = next_fill

    return comb_logic, seq_logic


@block
def EdgeCaptureTop(
    sig0,
    sig1,
    enable0,
    enable1,
    rd_ack0,
    rd_ack1,
    clock,
    reset,
    event_stb0,
    event_stb1,
    polarity0,
    polarity1,
    empty0,
    empty1,
    full0,
    full1,
    overflow0,
    overflow1,
    record0,
    record1,
    depth0=8,
    depth1=16,
    tick_width=8,
):
    """Two fully independent capture channels sharing only clock and reset.

    A free running tick counter provides time stamps without buffering wait
    time: pausing a channel for any number of cycles adds no records and no
    per-record storage.
    """

    tick = Signal(intbv(0)[tick_width:])

    @always(clock.posedge)
    def tick_logic():
        if reset:
            tick.next = 0
        else:
            tick.next = tick + 1

    chan0 = EventChannel(
        sig0, enable0, rd_ack0, tick, clock, reset,
        event_stb0, polarity0, empty0, full0, overflow0, record0,
        depth=depth0, tick_width=tick_width,
    )
    chan1 = EventChannel(
        sig1, enable1, rd_ack1, tick, clock, reset,
        event_stb1, polarity1, empty1, full1, overflow1, record1,
        depth=depth1, tick_width=tick_width,
    )

    return tick_logic, chan0, chan1
