"""Sequence-tagged independent fanout for two stream consumers.

Each enabled branch owns a finite first-word-fall-through queue and separate
receive/completion counters. Source readiness is the conjunction of enabled
branch capacity, so a stalled branch exposes exact per-branch backpressure while
the other branch continues draining its own copy.
"""

from __future__ import absolute_import
from __future__ import print_function

import veriloggen.core.vtypes as vtypes
from veriloggen.core.vtypes import If, Posedge
from veriloggen.core.module import Module


def mkDualFanout(name='dual_fanout', datawidth=32, seqwidth=8,
                 depth=8, countwidth=16):
    if depth < 2 or (depth & (depth - 1)) != 0:
        raise ValueError('depth must be a power of two and at least 2')
    if countwidth < seqwidth:
        raise ValueError('countwidth must be at least seqwidth')

    addrwidth = depth.bit_length() - 1
    packed_width = datawidth + seqwidth

    m = Module(name)

    clk = m.Input('CLK')
    rst = m.Input('RST')

    s_valid = m.Input('s_valid')
    s_data = m.Input('s_data', datawidth)
    s_ready = m.Output('s_ready')

    fast_enable = m.Input('fast_enable')
    fast_ready = m.Input('fast_ready')
    fast_valid = m.Output('fast_valid')
    fast_data = m.Output('fast_data', datawidth)
    fast_seq = m.Output('fast_seq', seqwidth)
    fast_done = m.Input('fast_done')
    fast_done_seq = m.Input('fast_done_seq', seqwidth)

    slow_enable = m.Input('slow_enable')
    slow_ready = m.Input('slow_ready')
    slow_valid = m.Output('slow_valid')
    slow_data = m.Output('slow_data', datawidth)
    slow_seq = m.Output('slow_seq', seqwidth)
    slow_done = m.Input('slow_done')
    slow_done_seq = m.Input('slow_done_seq', seqwidth)

    input_count = m.OutputReg('input_count', countwidth, initval=0)
    blocked_seq = m.Output('blocked_seq', seqwidth)
    backpressure = m.Output('backpressure')
    blocked_by_fast = m.Output('blocked_by_fast')
    blocked_by_slow = m.Output('blocked_by_slow')

    fast_queue_full = m.Output('fast_queue_full')
    slow_queue_full = m.Output('slow_queue_full')
    fast_recv_count = m.OutputReg('fast_recv_count', countwidth, initval=0)
    fast_completed_count = m.OutputReg(
        'fast_completed_count', countwidth, initval=0)
    fast_last_recv_seq = m.OutputReg(
        'fast_last_recv_seq', seqwidth, initval=0)
    fast_last_done_seq = m.OutputReg(
        'fast_last_done_seq', seqwidth, initval=0)
    fast_queue_count = m.Output('fast_queue_count', countwidth)
    fast_pending_count = m.Output('fast_pending_count', countwidth)
    fast_unconsumed_count = m.Output('fast_unconsumed_count', countwidth)

    slow_recv_count = m.OutputReg('slow_recv_count', countwidth, initval=0)
    slow_completed_count = m.OutputReg(
        'slow_completed_count', countwidth, initval=0)
    slow_last_recv_seq = m.OutputReg(
        'slow_last_recv_seq', seqwidth, initval=0)
    slow_last_done_seq = m.OutputReg(
        'slow_last_done_seq', seqwidth, initval=0)
    slow_queue_count = m.Output('slow_queue_count', countwidth)
    slow_pending_count = m.Output('slow_pending_count', countwidth)
    slow_unconsumed_count = m.Output('slow_unconsumed_count', countwidth)

    fast_mem = m.Reg('fast_mem', packed_width, depth)
    slow_mem = m.Reg('slow_mem', packed_width, depth)

    fast_wr_addr = m.Reg('fast_wr_addr', addrwidth, initval=0)
    slow_wr_addr = m.Reg('slow_wr_addr', addrwidth, initval=0)
    fast_rd_addr = m.Reg('fast_rd_addr', addrwidth, initval=0)
    slow_rd_addr = m.Reg('slow_rd_addr', addrwidth, initval=0)
    fast_occupancy = m.Reg('fast_occupancy', countwidth, initval=0)
    slow_occupancy = m.Reg('slow_occupancy', countwidth, initval=0)

    current_seq = m.TmpWire(seqwidth, prefix='current_seq')
    current_seq.assign(vtypes.Slice(input_count, seqwidth - 1, 0))
    write_packed = vtypes.Cat(current_seq, s_data)

    blocked_seq.assign(vtypes.Slice(input_count, seqwidth - 1, 0))

    fast_head = m.Wire('fast_head', packed_width)
    slow_head = m.Wire('slow_head', packed_width)
    fast_head.assign(fast_mem[fast_rd_addr])
    slow_head.assign(slow_mem[slow_rd_addr])

    fast_data.assign(vtypes.Slice(fast_head, datawidth - 1, 0))
    slow_data.assign(vtypes.Slice(slow_head, datawidth - 1, 0))
    fast_seq.assign(vtypes.Slice(fast_head, packed_width - 1, datawidth))
    slow_seq.assign(vtypes.Slice(slow_head, packed_width - 1, datawidth))

    fast_queue_full.assign(fast_occupancy == depth)
    slow_queue_full.assign(slow_occupancy == depth)
    fast_valid.assign(vtypes.Ands(
        fast_enable, vtypes.Not(fast_occupancy == 0)))
    slow_valid.assign(vtypes.Ands(
        slow_enable, vtypes.Not(slow_occupancy == 0)))

    fast_handshake = vtypes.Ands(fast_valid, fast_ready)
    slow_handshake = vtypes.Ands(slow_valid, slow_ready)

    fast_can_accept = vtypes.Ors(
        vtypes.Not(fast_enable),
        vtypes.Not(fast_queue_full),
        fast_handshake,
    )
    slow_can_accept = vtypes.Ors(
        vtypes.Not(slow_enable),
        vtypes.Not(slow_queue_full),
        slow_handshake,
    )

    s_ready.assign(vtypes.Ands(fast_can_accept, slow_can_accept))
    source_handshake = vtypes.Ands(s_valid, s_ready)
    fast_write = vtypes.Ands(source_handshake, fast_enable)
    slow_write = vtypes.Ands(source_handshake, slow_enable)

    backpressure.assign(vtypes.Ands(s_valid, vtypes.Not(s_ready)))
    blocked_by_fast.assign(vtypes.Ands(backpressure, fast_queue_full))
    blocked_by_slow.assign(vtypes.Ands(backpressure, slow_queue_full))

    fast_queue_count.assign(fast_occupancy)
    slow_queue_count.assign(slow_occupancy)
    fast_pending_count.assign(
        fast_recv_count - fast_completed_count)
    slow_pending_count.assign(
        slow_recv_count - slow_completed_count)
    fast_unconsumed_count.assign(
        fast_occupancy + fast_recv_count - fast_completed_count)
    slow_unconsumed_count.assign(
        slow_occupancy + slow_recv_count - slow_completed_count)

    reset_statements = [
        input_count(0),
        fast_recv_count(0),
        fast_completed_count(0),
        fast_last_recv_seq(0),
        fast_last_done_seq(0),
        slow_recv_count(0),
        slow_completed_count(0),
        slow_last_recv_seq(0),
        slow_last_done_seq(0),
        fast_wr_addr(0),
        slow_wr_addr(0),
        fast_rd_addr(0),
        slow_rd_addr(0),
        fast_occupancy(0),
        slow_occupancy(0),
    ]

    body = [
        If(source_handshake)(input_count(input_count + 1)),
        If(fast_write)(
            fast_mem[fast_wr_addr](write_packed),
            fast_wr_addr(fast_wr_addr + 1),
        ),
        If(slow_write)(
            slow_mem[slow_wr_addr](write_packed),
            slow_wr_addr(slow_wr_addr + 1),
        ),
    ]

    fast_occupancy_update = If(vtypes.Ands(
        fast_write, vtypes.Not(fast_handshake)))(
        fast_occupancy(fast_occupancy + 1))
    fast_occupancy_update.Elif(vtypes.Ands(
        fast_handshake, vtypes.Not(fast_write)))(
        fast_occupancy(fast_occupancy - 1))
    body.append(fast_occupancy_update)

    slow_occupancy_update = If(vtypes.Ands(
        slow_write, vtypes.Not(slow_handshake)))(
        slow_occupancy(slow_occupancy + 1))
    slow_occupancy_update.Elif(vtypes.Ands(
        slow_handshake, vtypes.Not(slow_write)))(
        slow_occupancy(slow_occupancy - 1))
    body.append(slow_occupancy_update)

    body.extend([
        If(fast_handshake)(
            fast_rd_addr(fast_rd_addr + 1),
            fast_recv_count(fast_recv_count + 1),
            fast_last_recv_seq(fast_seq),
        ),
        If(slow_handshake)(
            slow_rd_addr(slow_rd_addr + 1),
            slow_recv_count(slow_recv_count + 1),
            slow_last_recv_seq(slow_seq),
        ),
        If(fast_done)(
            fast_completed_count(fast_completed_count + 1),
            fast_last_done_seq(fast_done_seq),
        ),
        If(slow_done)(
            slow_completed_count(slow_completed_count + 1),
            slow_last_done_seq(slow_done_seq),
        ),
    ])

    m.Always(Posedge(clk))(
        If(rst)(*reset_statements).Else(*body)
    )

    return m


mkDualIndependentFanout = mkDualFanout
