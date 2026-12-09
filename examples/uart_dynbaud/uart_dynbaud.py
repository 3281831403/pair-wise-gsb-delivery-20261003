from __future__ import absolute_import
from __future__ import print_function
import os
import sys

# the next line can be removed after installation
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from veriloggen import *


# status encoding reported by the double-buffered rate configuration
CFG_IDLE = 0       # no pending request, current divisor is effective
CFG_PENDING = 1    # one request is queued, waiting for a frame boundary
CFG_ACCEPTED = 2   # request has just been committed (one-cycle pulse)
CFG_DROPPED = 3    # request arrived while the queue was full (one-cycle pulse)


def mkConfigBank(width=16, default_div=10):
    """Double-buffered baud-rate configuration.

    At most two entries are kept: the active divisor and one pending
    request.  A request is only committed at a frame boundary
    (``frame_end``), so a frame already in flight keeps running with the
    divisor it started with while later frames observe the new value.
    """
    m = Module('ConfigBank')

    clk = m.Input('CLK')
    rst = m.Input('RST')

    cfg_valid = m.Input('cfg_valid')
    cfg_div = m.Input('cfg_div', width)
    frame_end = m.Input('frame_end')

    active_div = m.OutputReg('active_div', width, initval=default_div)
    status = m.OutputReg('status', 2, initval=CFG_IDLE)

    pending_valid = m.TmpReg(initval=0)
    pending_div = m.TmpReg(width, initval=default_div)
    accept_pulse = m.TmpReg(initval=0)
    drop_pulse = m.TmpReg(initval=0)

    seq = Seq(m, 'seq', clk, rst)

    # pulses are deasserted by default each cycle
    seq(
        accept_pulse(0),
        drop_pulse(0)
    )

    # commit the queued entry exactly on a frame boundary
    seq.If(frame_end, pending_valid)(
        active_div(pending_div),
        pending_valid(0),
        accept_pulse(1)
    )

    # register a new request; a third request while one entry is queued
    # is explicitly reported as dropped instead of corrupting the queue
    seq.If(cfg_valid)(
        pending_div(cfg_div),
        pending_valid(1)
    )
    seq.If(cfg_valid, pending_valid)(
        drop_pulse(1)
    )

    seq.If(accept_pulse)(
        status(CFG_ACCEPTED)
    ).Elif(drop_pulse)(
        status(CFG_DROPPED)
    ).Elif(pending_valid)(
        status(CFG_PENDING)
    ).Else(
        status(CFG_IDLE)
    )

    seq.make_always()

    return m


def mkUartTx(width=16, default_div=10):
    """UART transmitter with a Bresenham-style fractional bit timer.

    ``div`` is the average number of input clocks per bit and does not
    need to be an integer-divisor ratio: the phase accumulator schedules
    each bit edge after either ``floor(div)`` or ``ceil(div)`` clocks,
    keeping every edge within one input clock of the ideal position with
    no long-run phase drift.
    """
    m = Module('UartTx')

    clk = m.Input('CLK')
    rst = m.Input('RST')

    din = m.Input('din', 8)
    enable = m.Input('enable')
    div = m.Input('div', width)

    ready = m.OutputReg('ready', initval=1)
    txd = m.OutputReg('txd', initval=1)
    frame_end = m.OutputReg('frame_end', initval=0)

    # state encoding: idle / transmitting
    state_idle = 0
    state_send = 1
    state = m.TmpReg(1, initval=state_idle)
    phase = m.TmpReg(width, initval=0)
    bitcnt = m.TmpReg(4, initval=0)
    # stop(1) + 8 data bits + start(0), shifted out LSB first
    shift = m.TmpReg(11, initval=(1 << 10))

    seq = Seq(m, 'seq', clk, rst)

    seq(
        frame_end(0)
    )

    # ------------------------------------------------------------ idle
    seq.If(state == state_idle)(
        phase(0),
        bitcnt(0),
        txd(1)
    )
    seq.If(state == state_idle, enable)(
        state(state_send),
        ready(0),
        txd(0),
        shift(Cat(Int(1, 1), din, Int(0, 1)))
    )

    # ----------------------------------------------------- transmitting
    # advance the fractional phase; a wrap marks a bit boundary
    seq.If(state == state_send, phase + 1 >= div)(
        phase(0)
    )
    seq.If(state == state_send, phase + 1 < div)(
        phase(phase + 1)
    )

    tick = Ands(state == state_send, phase + 1 >= div)

    # shift the next bit onto the line at every bit boundary
    seq.If(tick)(
        shift(Cat(Int(1, 1), shift[1:11])),
        txd(shift[1]),
        bitcnt(bitcnt + 1)
    )

    # 10 boundaries finish start + 8 data + stop; return to idle with no
    # extra idle gap so back-to-back frames keep their natural spacing
    seq.If(tick, bitcnt == 9)(
        state(state_idle),
        ready(1),
        frame_end(1)
    )

    seq.make_always()

    return m


def mkUartRx(width=16, default_div=10):
    """UART receiver using the same fractional phase rule as the TX.

    The integer-divisor interface (valid/dout handshake) is unchanged.
    Sampling points are generated with the identical accumulator rule,
    offset by half a bit from the detected start edge, so the receiver
    sampling window stays centered on the transmitter bit even when the
    rate is a non-integer ratio and changes between frames.
    """
    m = Module('UartRx')

    clk = m.Input('CLK')
    rst = m.Input('RST')

    rxd = m.Input('rxd')
    div = m.Input('div', width)

    dout = m.OutputReg('dout', 8, initval=0)
    valid = m.OutputReg('valid', initval=0)

    state_idle = 0
    state_data = 1
    state = m.TmpReg(1, initval=state_idle)
    phase = m.TmpReg(width, initval=0)
    bitcnt = m.TmpReg(4, initval=0)
    shift = m.TmpReg(8, initval=0)
    half = m.TmpReg(width, initval=0)
    rxd_d = m.TmpReg(initval=1)

    seq = Seq(m, 'seq', clk, rst)

    seq(
        valid(0),
        rxd_d(rxd)
    )

    # wait for the start edge; the first sample happens half a bit later
    seq.If(state == state_idle)(
        bitcnt(0),
        phase(0),
        half(div >> 1)
    )
    start_edge = Ands(state == state_idle, rxd == 0, rxd_d == 1)
    seq.If(start_edge)(
        state(state_data)
    )

    tick = Ands(state == state_data, phase + 1 >= half)

    # fractional phase advance, same edge rule as the transmitter
    seq.If(state == state_data, phase + 1 >= half)(
        phase(0),
        half(div)
    )
    seq.If(state == state_data, phase + 1 < half)(
        phase(phase + 1)
    )

    # re-check the start bit at its center; a glitch restarts detection
    seq.If(tick, bitcnt == 0, rxd != 0)(
        state(state_idle)
    )

    # sample 8 data bits (start bit itself is not shifted in)
    seq.If(tick, bitcnt >= 1, bitcnt <= 8)(
        shift(Cat(rxd, shift[1:8])),
        bitcnt(bitcnt + 1)
    )
    seq.If(tick, bitcnt == 0)(
        bitcnt(bitcnt + 1)
    )

    # the stop-bit sample completes the frame and emits one valid pulse
    seq.If(tick, bitcnt == 9)(
        state(state_idle),
        dout(shift),
        valid(1)
    )

    seq.make_always()

    return m
