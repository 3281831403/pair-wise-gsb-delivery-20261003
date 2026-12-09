from __future__ import absolute_import
from __future__ import print_function
import os
import sys

# the next line can be removed after installation
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from veriloggen import *
import uart_dynbaud as dut


def mkResetTest(width=16, default_div=10):
    m = Module('reset_test')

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

    bank = dut.mkConfigBank(width=width, default_div=default_div)
    tx = dut.mkUartTx(width=width, default_div=default_div)
    m.Instance(bank, 'bank',
               params=m.connect_params(bank),
               ports=[clk, rst, cfg_valid, cfg_div, frame_end,
                      active_div, status])
    m.Instance(tx, 'tx',
               params=m.connect_params(tx),
               ports=[clk, rst, din, enable, active_div,
                      ready, txd, frame_end])

    fail = m.Reg('fail', 8, initval=0)

    m.Initial(
        clk(0),
        Forever(clk(Not(clk), ldelay=5))
    )

    body = [
        rst(0),
        Delay(100),
        rst(1),
        Delay(100),
        rst(0),
        fail(0),
        Event(Posedge(clk)),
        Event(Posedge(clk)),

        # baseline after reset: default divisor, idle status, idle line
        Systask('display', 'POWERON active=%0d status=%0d txd=%0d ready=%0d',
                active_div, status, txd, ready),
        If(Ors(active_div != default_div,
               status != dut.CFG_IDLE,
               txd != 1, ready != 1))(
            Systask('display', 'NG poweron'),
            fail(fail + 1)
        ),

        # queue a request that never reaches a frame boundary
        Event(Negedge(clk)),
        cfg_div(77),
        cfg_valid(1),
        Event(Negedge(clk)),
        cfg_valid(0),
        Event(Posedge(clk)),  # pending register latches
        Event(Posedge(clk)),  # status reflects the pending entry
        Systask('display', 'QUEUED active=%0d status=%0d', active_div, status),
        If(Ors(active_div != default_div, status != dut.CFG_PENDING))(
            Systask('display', 'NG queued'),
            fail(fail + 1)
        ),

        # reset while the request is still pending: it must be discarded
        # and the bank must return to a clean, identifiable default state
        rst(1),
        Event(Posedge(clk)),
        Event(Posedge(clk)),
        Systask('display', 'INRESET active=%0d status=%0d txd=%0d ready=%0d',
                active_div, status, txd, ready),
        If(Ors(txd != 1, ready != 1))(
            Systask('display', 'NG inreset-line'),
            fail(fail + 1)
        ),
        rst(0),
        Event(Posedge(clk)),
        Event(Posedge(clk)),
        Systask('display', 'AFTERRST active=%0d status=%0d txd=%0d ready=%0d',
                active_div, status, txd, ready),
        If(Ors(active_div != default_div,
               status != dut.CFG_IDLE,
               txd != 1, ready != 1))(
            Systask('display', 'NG afterreset'),
            fail(fail + 1)
        ),

        Systask('display', 'RESET-FAILS=%0d', fail),
        Systask('finish'),
    ]
    m.Initial(*body)

    return m


def test_reset():
    m = mkResetTest()
    code = m.to_verilog()

    import subprocess
    import tempfile

    fd, path = tempfile.mkstemp(suffix='.v')
    os.close(fd)
    with open(path, 'w') as f:
        f.write(code)

    out = path + '.out'
    subprocess.check_call(['iverilog', '-g2012', '-s', 'reset_test',
                           '-o', out, path])
    text = subprocess.check_output(['vvp', out]).decode()

    assert 'NG ' not in text, text
    assert 'RESET-FAILS=0' in text, text
    # the pending request is gone after reset, default state identifiable
    assert 'AFTERRST active=10 status=0 txd=1 ready=1' in text, text


if __name__ == '__main__':
    test_reset()
    print('reset test OK')
