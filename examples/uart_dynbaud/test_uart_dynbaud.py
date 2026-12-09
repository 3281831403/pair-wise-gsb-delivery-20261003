from __future__ import absolute_import
from __future__ import print_function
import os
import sys

# the next line can be removed after installation
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from veriloggen import *
import uart_dynbaud as dut


# driver opcodes
OP_NOP = 0
OP_SEND = 1
OP_CFG = 2
OP_WAIT = 3
OP_HALT = 4

# ConfigBank status codes (kept in sync with uart_dynbaud)
ST_IDLE = dut.CFG_IDLE
ST_PENDING = dut.CFG_PENDING
ST_ACCEPTED = dut.CFG_ACCEPTED
ST_DROPPED = dut.CFG_DROPPED


# (opcode, byte, divisor):
#   SEND drives a data word, CFG queues a rate request,
#   WAIT idles one driver slot, HALT ends the stimulus program.
PROGRAM = [
    (OP_CFG, 0, 7),
    (OP_SEND, 0x55, 0),    # frame 1 runs with the committed divisor 7
    (OP_SEND, 0x33, 0),    # back-to-back frame, no extra idle gap
    (OP_CFG, 0, 13),
    (OP_SEND, 0xA5, 0),    # request 13 becomes active for this frame
    (OP_WAIT, 0, 0),
    (OP_CFG, 0, 9),
    (OP_CFG, 0, 11),       # overwrites 9 while it is still queued -> dropped
    (OP_SEND, 0x0F, 0),    # runs with 11 (the last queued value)
    (OP_SEND, 0xF0, 0),
    (OP_CFG, 0, 10),
    (OP_WAIT, 0, 0),       # queued request applies at the next boundary
    (OP_SEND, 0x00, 0),    # integer divisor frame
    (OP_SEND, 0xFF, 0),
    (OP_HALT, 0, 0),
]

EXPECTED_BYTES = [0x55, 0x33, 0xA5, 0x0F, 0xF0, 0x00, 0xFF]


def mkTest(width=16, default_div=10, program=None, expected=None):
    if program is None:
        program = PROGRAM
    if expected is None:
        expected = EXPECTED_BYTES

    m = Module('test')

    clk = m.Reg('CLK')
    rst = m.Reg('RST')

    din = m.Reg('din', 8, initval=0)
    enable = m.Reg('enable', initval=0)
    cfg_valid = m.Reg('cfg_valid', initval=0)
    cfg_div = m.Reg('cfg_div', width, initval=default_div)

    ready = m.Wire('ready')
    txd = m.Wire('txd')
    frame_end = m.Wire('frame_end')
    active_div = m.Wire('active_div', width)
    status = m.Wire('status', 2)
    dout = m.Wire('dout', 8)
    valid = m.Wire('valid')
    rxd = m.Wire('rxd')
    rxd.assign(txd)

    bank = dut.mkConfigBank(width=width, default_div=default_div)
    tx = dut.mkUartTx(width=width, default_div=default_div)
    rx = dut.mkUartRx(width=width, default_div=default_div)

    m.Instance(bank, 'bank',
               params=m.connect_params(bank),
               ports=[clk, rst, cfg_valid, cfg_div, frame_end,
                      active_div, status])
    m.Instance(tx, 'tx',
               params=m.connect_params(tx),
               ports=[clk, rst, din, enable, active_div,
                      ready, txd, frame_end])
    m.Instance(rx, 'rx',
               params=m.connect_params(rx),
               ports=[clk, rst, rxd, active_div, dout, valid])

    prog_len = len(program)
    addrwidth = 8
    op_mem = m.TmpReg(8, dims=prog_len)
    byte_mem = m.TmpReg(8, dims=prog_len)
    div_mem = m.TmpReg(width, dims=prog_len)

    # ----------------------------------------------------------- driver
    drv = FSM(m, 'drv', clk, rst)
    pc = m.TmpReg(addrwidth, initval=0)
    op = m.TmpReg(8, initval=OP_NOP)
    arg_byte = m.TmpReg(8, initval=0)
    arg_div = m.TmpReg(width, initval=0)

    # fetch: read one program entry and pulse the control inputs low
    drv(
        enable(0),
        cfg_valid(0),
        op(op_mem[pc]),
        arg_byte(byte_mem[pc]),
        arg_div(div_mem[pc])
    )
    drv.If(pc < prog_len).goto_next()

    # execute: drive the request for exactly one cycle.  A SEND only
    # retires once ready was high together with the enable pulse, so a
    # busy transmitter applies backpressure without duplicating a word
    drv.If(op == OP_SEND, ready)(
        din(arg_byte),
        enable(1),
        pc(pc + 1)
    )
    drv.If(op == OP_CFG)(
        cfg_div(arg_div),
        cfg_valid(1),
        pc(pc + 1)
    )
    drv.If(Ors(op == OP_NOP, op == OP_WAIT))(
        pc(pc + 1)
    )
    # HALT parks the driver; the simulation timeout ends the run
    drv.goto_init()
    drv.make_always()

    # ----------------------------------------------------- scoreboard
    mon = Seq(m, 'mon', clk, rst)
    exp_len = len(expected)
    exp_mem = m.TmpReg(8, dims=exp_len)
    exp_idx = m.TmpReg(addrwidth, initval=0)
    err_count = m.TmpReg(8, initval=0)
    rx_count = m.TmpReg(addrwidth, initval=0)

    mon.If(valid, exp_idx < exp_len)(
        Systask('display', 'RX byte=%02x expect=%02x %s',
                dout, exp_mem[exp_idx],
                Mux(dout == exp_mem[exp_idx], 'OK', 'NG'))
    )
    mon.If(valid, exp_idx < exp_len, dout != exp_mem[exp_idx])(
        err_count(err_count + 1)
    )
    mon.If(valid, exp_idx < exp_len)(
        exp_idx(exp_idx + 1),
        rx_count(rx_count + 1)
    )
    mon.If(valid, exp_idx >= exp_len)(
        Systask('display', 'RX-UNEXPECTED byte=%02x', dout),
        err_count(err_count + 1)
    )
    mon.make_always()

    # --------------------- line integrity: no narrow glitches on txd
    chk = Seq(m, 'chk', clk, rst)
    txd_d = m.TmpReg(initval=1)
    txd_age = m.TmpReg(width, initval=0)
    arm_age = m.TmpReg(2, initval=0)
    # X values during reset/startup must not be treated as real edges
    line_known = m.TmpWire()
    line_known.assign(Ands(Ors(txd == 0, txd == 1),
                           Ors(txd_d == 0, txd_d == 1)))
    edge_pulse = m.TmpWire()
    edge_pulse.assign(Ands(line_known, txd != txd_d, arm_age == 0))

    # delay the level register by one block so edge_pulse is a clean
    # one-cycle pulse instead of firing on stale non-blocking values
    chk(
        txd_d(txd)
    )
    # a rate change commits exactly at a frame boundary; re-baseline the
    # checker for two cycles so the commit instant is not seen as an edge
    chk.If(frame_end)(
        arm_age(2),
        txd_age(0)
    ).Elif(arm_age > 0)(
        arm_age(arm_age - 1)
    )
    # every UART level must hold for at least half a bit; evaluate the
    # duration of the level that just ended exactly once per edge
    min_width = m.TmpWire()
    min_width.assign((active_div >> 1) - 2)
    chk.If(edge_pulse)(
        Systask('display', 'EDGE age=%0d div=%0d %s',
                txd_age, active_div,
                Mux(txd_age >= min_width, 'ok', 'GLITCH'))
    )
    chk.If(edge_pulse, txd_age < min_width)(
        err_count(err_count + 1)
    )
    chk.If(edge_pulse)(
        txd_age(0)
    ).Else(
        txd_age.inc()
    )
    chk.make_always()

    # load program and expected data at time zero
    init_stmts = []
    for idx, (opcode, byte_val, div_val) in enumerate(program):
        init_stmts.extend((
            op_mem[idx](opcode),
            byte_mem[idx](byte_val),
            div_mem[idx](div_val),
        ))
    for idx, byte_val in enumerate(expected):
        init_stmts.append(exp_mem[idx](byte_val))
    m.Initial(*init_stmts)

    simulation.setup_waveform(m, m.get_vars())
    simulation.setup_clock(m, clk, hperiod=5)
    init_rst = simulation.setup_reset(m, rst, m.make_reset(), period=100)
    init_rst.add(
        Delay(20000),
        Systask('display', 'SUMMARY rx=%0d expect=%0d err=%0d',
                rx_count, exp_len, err_count),
        Systask('finish'),
    )

    return m


def test_loopback():
    m = mkTest()
    code = m.to_verilog()

    import subprocess
    import tempfile

    fd, path = tempfile.mkstemp(suffix='.v')
    os.close(fd)
    with open(path, 'w') as f:
        f.write(code)

    out = path + '.out'
    subprocess.check_call(['iverilog', '-g2012', '-s', 'test',
                           '-o', out, path])
    text = subprocess.check_output(['vvp', out]).decode()

    rx_lines = [line for line in text.splitlines()
                if line.startswith('RX byte=')]
    assert len(rx_lines) == len(EXPECTED_BYTES), text
    for line in rx_lines:
        assert line.endswith('OK'), line
    assert 'GLITCH' not in text, text
    summary = next(line for line in text.splitlines()
                   if line.startswith('SUMMARY '))
    assert 'err=0' in summary, summary


if __name__ == '__main__':
    test = mkTest()
    verilog = test.to_verilog('tmp.v')
    print(verilog)

    sim = simulation.Simulator(test)
    rslt = sim.run()
    print(rslt)
