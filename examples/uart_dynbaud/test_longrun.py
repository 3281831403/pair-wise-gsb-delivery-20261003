from __future__ import absolute_import
from __future__ import print_function
import os
import sys

# the next line can be removed after installation
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from veriloggen import *
import uart_dynbaud as dut


# fractional (non-integer) divisors rotated every frame
RATES = [7, 13, 11, 9, 17, 6, 15]
NFRAMES = 42


def _bytes():
    # deterministic pseudo-random data pattern
    data = []
    seed = 0x1d
    for _ in range(NFRAMES):
        seed = (seed * 1103515245 + 12345) & 0xFF
        data.append(seed)
    return data


EXPECTED = _bytes()


def mkLongRunTest(width=16, default_div=10):
    m = Module('longrun_test')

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

    n = len(EXPECTED)
    data_mem = m.TmpReg(8, dims=n)
    rate_mem = m.TmpReg(width, dims=n)
    init_stmts = []
    for i, byte in enumerate(EXPECTED):
        init_stmts.append(data_mem[i](byte))
        init_stmts.append(rate_mem[i](RATES[i % len(RATES)]))
    m.Initial(*init_stmts)

    # receiver scoreboard: every valid word must match the next expected
    rx_seq = Seq(m, 'rx_seq', clk, rst)
    rx_idx = m.TmpReg(8, initval=0)
    err = m.TmpReg(8, initval=0)
    rx_seq.If(valid)(
        Systask('display', 'RX %0d got=%02x want=%02x %s',
                rx_idx, dout, data_mem[rx_idx],
                Mux(dout == data_mem[rx_idx], 'ok', 'NG'))
    )
    rx_seq.If(valid, dout != data_mem[rx_idx])(
        err(err + 1)
    )
    rx_seq.If(valid)(
        rx_idx(rx_idx + 1)
    )
    rx_seq.make_always()

    # line integrity: count any level shorter than half a bit
    line = Seq(m, 'line', clk, rst)
    txd_d = m.TmpReg(initval=1)
    age = m.TmpReg(width, initval=0)
    # start masked so the post-reset baseline edge is not measured
    arm = m.TmpReg(4, initval=4)
    known = m.TmpWire()
    known.assign(Ands(Ors(txd == 0, txd == 1), Ors(txd_d == 0, txd_d == 1)))
    edge = m.TmpWire()
    edge.assign(Ands(known, txd != txd_d, arm == 0))
    line(txd_d(txd))
    line.If(frame_end)(
        arm(2),
        age(0)
    ).Elif(arm > 0)(
        arm(arm - 1)
    )
    line.If(edge, age < (active_div >> 1) - 2)(
        Systask('display', 'GLITCH age=%0d div=%0d', age, active_div),
        err(err + 1)
    )
    line.If(edge)(
        age(0)
    ).Else(
        age.inc()
    )
    line.make_always()

    # driver synchronized to the ready handshake: after the enable pulse,
    # wait for the frame to start (ready low) and finish (ready high), so
    # fractional ceil/floor jitter cannot accumulate into drift
    body = [Event(Posedge(clk)) for _ in range(20)]
    for i in range(n):
        body.extend((
            cfg_div(rate_mem[i]),
            cfg_valid(1),
            Event(Posedge(clk)),
            cfg_valid(0),
            din(data_mem[i]),
            enable(1),
            Event(Posedge(clk)),
            enable(0),
        ))
        body.append(
            While(ready == 1)(
                Event(Posedge(clk))
            )
        )
        body.append(
            While(ready == 0)(
                Event(Posedge(clk))
            )
        )
    body.extend((
        Systask('display', 'LONGRUN got=%0d want=%0d err=%0d',
                rx_idx, n, err),
        Systask('finish'),
    ))

    m.Initial(
        clk(0),
        Forever(clk(Not(clk), ldelay=5))
    )
    m.Initial(*body)
    simulation.setup_reset(m, rst, m.make_reset(), period=100)

    return m


def test_longrun():
    m = mkLongRunTest()
    code = m.to_verilog()

    import subprocess
    import tempfile

    fd, path = tempfile.mkstemp(suffix='.v')
    os.close(fd)
    with open(path, 'w') as f:
        f.write(code)

    out = path + '.out'
    subprocess.check_call(['iverilog', '-g2012', '-s', 'longrun_test',
                           '-o', out, path])
    text = subprocess.check_output(['vvp', out]).decode()

    rx_lines = [line for line in text.splitlines()
                if line.startswith('RX ')]
    assert len(rx_lines) == len(EXPECTED), text
    for line in rx_lines:
        assert line.endswith('ok'), line
    assert 'GLITCH' not in text, text
    summary = next(line for line in text.splitlines()
                   if line.startswith('LONGRUN '))
    assert 'err=0' in summary, summary


if __name__ == '__main__':
    test_longrun()
    print('long-run test OK')
