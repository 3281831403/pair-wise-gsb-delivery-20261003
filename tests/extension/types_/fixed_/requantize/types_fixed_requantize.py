from __future__ import absolute_import
from __future__ import print_function
import sys
import os

# the next line can be removed after installation
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))))

from veriloggen import *
import veriloggen.types.fixed as fixed


def mkLed(round_mode=fixed.ROUND_EVEN):
    m = Module('blinkled')
    clk = m.Input('CLK')
    rst = m.Input('RST')

    # High-precision signed sample: width 10, binary point 3.
    sample = fixed.FixedInput(m, 'sample_in', width=10, point=3,
                               signed=True)
    # Narrow signed destination: width 4, binary point 0.
    result = fixed.requantize(sample, 0, width=4, round_mode=round_mode)
    quantized = fixed.FixedOutput(m, 'quantized', width=4, point=0,
                                  signed=True)
    quantized.assign_raw(result.value)

    # Independently observable completion status of this conversion.
    m.Output('exact', 1).assign(result.exact)
    m.Output('rounded', 1).assign(result.rounded)
    m.Output('saturated', 1).assign(result.saturated)

    return m


def mkTest(round_mode=fixed.ROUND_EVEN):
    m = Module('test')

    led = mkLed(round_mode)

    uut = Submodule(m, led, name='uut')
    clk = uut['CLK']
    rst = uut['RST']

    simulation.setup_clock(m, clk, hperiod=5)
    init = simulation.setup_reset(m, rst, m.make_reset(), period=100)

    init.add(
        Delay(1000 * 100),
        Systask('finish'),
    )

    return m


if __name__ == '__main__':
    test = mkTest()
    verilog = test.to_verilog(filename='tmp.v')
    print(verilog)

    sim = simulation.Simulator(test)
    rslt = sim.run()
    print(rslt)
