from __future__ import absolute_import
from __future__ import print_function
import os
import sys

# the next line can be removed after installation
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from veriloggen import *
import uart_dynbaud as dut


# Directed stimulus: (cfg_valid, cfg_div, frame_end) per clock cycle.
PROGRAM = [
    (0, 0, 0),          # idle
    (1, 7, 0),          # request queued while no frame is active
    (0, 7, 0),          # stays pending
    (0, 7, 1),          # boundary commits it
    (0, 7, 0),
    (1, 13, 0),         # new request during a frame
    (1, 11, 0),         # overwrite while queued -> dropped
    (0, 11, 0),
    (0, 11, 1),         # boundary commits the surviving value
    (0, 11, 0),
    (1, 9, 1),          # request and boundary in the same cycle
    (0, 9, 0),
    (0, 9, 1),          # it must commit at the next boundary
    (0, 9, 0),
]

# Expected (status, active_div) visible one cycle after each stimulus,
# because the bank outputs are all registered.
EXPECTED = [
    (dut.CFG_IDLE, 10),
    (dut.CFG_PENDING, 10),
    (dut.CFG_PENDING, 10),
    (dut.CFG_ACCEPTED, 7),
    (dut.CFG_IDLE, 7),
    (dut.CFG_PENDING, 7),
    (dut.CFG_DROPPED, 7),
    (dut.CFG_PENDING, 7),
    (dut.CFG_ACCEPTED, 11),
    (dut.CFG_IDLE, 11),
    (dut.CFG_PENDING, 9),       # request 9 queues after the same-edge commit
    (dut.CFG_PENDING, 9),       # held for the next boundary
    (dut.CFG_ACCEPTED, 9),
    (dut.CFG_IDLE, 9),
]


def mkConfigTest(width=16, default_div=10):
    m = Module('config_test')

    clk = m.Reg('CLK')
    rst = m.Reg('RST')
    cfg_valid = m.Reg('cfg_valid', initval=0)
    cfg_div = m.Reg('cfg_div', width, initval=default_div)
    frame_end = m.Reg('frame_end', initval=0)

    active_div = m.Wire('active_div', width)
    status = m.Wire('status', 2)
    fail = m.Reg('fail', 8, initval=0)

    bank = dut.mkConfigBank(width=width, default_div=default_div)
    m.Instance(bank, 'bank',
               params=m.connect_params(bank),
               ports=[clk, rst, cfg_valid, cfg_div, frame_end,
                      active_div, status])

    n = len(PROGRAM)
    v_mem = m.TmpReg(1, dims=n)
    d_mem = m.TmpReg(width, dims=n)
    e_mem = m.TmpReg(1, dims=n)
    s_mem = m.TmpReg(2, dims=n)
    a_mem = m.TmpReg(width, dims=n)

    load = []
    for i, (valid, div_val, end) in enumerate(PROGRAM):
        load.extend((v_mem[i](valid), d_mem[i](div_val), e_mem[i](end)))
    for i, (stat, active) in enumerate(EXPECTED):
        load.extend((s_mem[i](stat), a_mem[i](active)))

    m.Initial(
        clk(0),
        Forever(clk(Not(clk), ldelay=5))
    )

    # cycle-accurate driver: apply stimulus k, then on the next edge the
    # registered response must match EXPECTED[k]
    body = [
        rst(0),
        Delay(100),
        rst(1),
        Delay(100),
        rst(0),
        fail(0),
        Event(Posedge(clk)),
    ]
    for i in range(n):
        body.extend((
            cfg_valid(v_mem[i]),
            cfg_div(d_mem[i]),
            frame_end(e_mem[i]),
            Event(Posedge(clk)),
            # let the registered bank outputs settle before sampling
            Event(Posedge(clk)),
            Systask('display',
                    'ROW %0d got=(%0d,%0d) want=(%0d,%0d) %s',
                    Int(i, width=8), status, active_div,
                    s_mem[i], a_mem[i],
                    Mux(Ands(status == s_mem[i],
                             active_div == a_mem[i]), 'ok', 'NG')),
        ))
        body.append(
            If(Ors(status != s_mem[i], active_div != a_mem[i]))(
                fail(fail + 1)
            )
        )
    body.extend((
        Systask('display', 'CONFIG-FAILS=%0d', fail),
        Systask('finish'),
    ))
    m.Initial(*load)
    m.Initial(*body)

    return m


def test_config_bank():
    m = mkConfigTest()
    code = m.to_verilog()

    import subprocess
    import tempfile

    fd, path = tempfile.mkstemp(suffix='.v')
    os.close(fd)
    with open(path, 'w') as f:
        f.write(code)

    out = path + '.out'
    subprocess.check_call(['iverilog', '-g2012', '-s', 'config_test',
                           '-o', out, path])
    text = subprocess.check_output(['vvp', out]).decode()

    rows = [line for line in text.splitlines() if line.startswith('ROW ')]
    assert len(rows) == len(EXPECTED), text
    for line in rows:
        assert line.endswith('ok'), line
    assert 'CONFIG-FAILS=0' in text, text


if __name__ == '__main__':
    test_config_bank()
    print('config bank test OK')
