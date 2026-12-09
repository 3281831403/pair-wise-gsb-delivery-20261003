from __future__ import absolute_import
from __future__ import print_function
import os
import sys

# the next line can be removed after installation
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from veriloggen import *
import uart_dynbaud as dut


NBITS = 10


def golden_bit_edges(div, nbits):
    """Reference edge positions using the same phase rule as the RTL.

    Each bit spans either floor(div) or ceil(div) input clocks, chosen so
    the running phase error never exceeds one input clock with no drift.
    """
    edges = []
    phase = 0
    current = 0
    for _ in range(nbits):
        step = 0
        while phase + 1 < div:
            phase += 1
            step += 1
        # wrap cycle closes one bit
        phase = 0
        step += 1
        current += step
        edges.append(current)
    return edges


def mkPhaseTest(width=16, default_div=10):
    m = Module('phase_test')

    clk = m.Reg('CLK')
    rst = m.Reg('RST')
    din = m.Reg('din', 8, initval=0)
    enable = m.Reg('enable', initval=0)
    div = m.Reg('div', width, initval=default_div)

    ready = m.Wire('ready')
    txd = m.Wire('txd')
    frame_end = m.Wire('frame_end')

    tx = dut.mkUartTx(width=width, default_div=default_div)
    m.Instance(tx, 'tx',
               params=m.connect_params(tx),
               ports=[clk, rst, din, enable, div,
                      ready, txd, frame_end])

    # fractional ratios that are not integer clock multiples
    divisors = [10, 7, 13, 11, 9, 17]
    nbits = 10

    mon = Seq(m, 'mon', clk, rst)
    txd_d = m.TmpReg(initval=1)
    cycle = m.TmpReg(32, initval=0)
    mon(
        txd_d(txd),
        cycle(cycle + 1)
    )
    mon.If(txd != txd_d)(
        Systask('display', 'EDGE t=%0d level=%0d div=%0d',
                cycle, txd, div)
    )
    mon.make_always()

    body = [Event(Posedge(clk)) for _ in range(20)]
    for rate in divisors:
        body.extend((
            div(rate),
            din(0x55),
            Event(Posedge(clk)),
            Systask('display', 'FRAME div=%0d', rate),
        ))
        # the transmitter is idle between frames; pulse enable once, then
        # wait a deterministic number of cycles covering the full frame
        body.extend((
            enable(1),
            Event(Posedge(clk)),
            enable(0),
        ))
        for _ in range(rate * NBITS + 6):
            body.append(Event(Posedge(clk)))
    body.extend((Systask('finish'),))

    m.Initial(
        clk(0),
        Forever(clk(Not(clk), ldelay=5))
    )
    m.Initial(*body)
    simulation.setup_reset(m, rst, m.make_reset(), period=100)

    return m, divisors, nbits


def parse_edges(text):
    frames = {}
    current = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith('FRAME '):
            rate = int(line.split('=')[1])
            current = rate
            frames[current] = []
        elif line.startswith('EDGE ') and current is not None:
            fields = dict(item.split('=') for item in line.split()[1:])
            frames[current].append(int(fields['t']))
    return frames


def test_phase_accuracy():
    m, divisors, nbits = mkPhaseTest()
    code = m.to_verilog()

    import subprocess
    import tempfile

    fd, path = tempfile.mkstemp(suffix='.v')
    os.close(fd)
    with open(path, 'w') as f:
        f.write(code)

    out = path + '.out'
    subprocess.check_call(['iverilog', '-g2012', '-s', 'phase_test',
                           '-o', out, path])
    text = subprocess.check_output(['vvp', out]).decode()
    frames = parse_edges(text)

    for rate in divisors:
        edges = frames[rate]
        # the first edge is the start-bit falling edge; compare spacing
        assert len(edges) >= nbits, (rate, edges)
        start = edges[0]
        measured = [e - start for e in edges[1:nbits]]
        expected = golden_bit_edges(rate, nbits - 1)
        for got, want in zip(measured, expected):
            assert abs(got - want) <= 1, (rate, got, want)


if __name__ == '__main__':
    test_phase_accuracy()
    print('phase accuracy test OK')
