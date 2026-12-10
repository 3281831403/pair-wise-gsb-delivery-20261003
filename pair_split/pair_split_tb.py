import py_misc_utils.module_utils as pymu

import pyxhdl as X
from pyxhdl import xlib as XL

pair_split_fifo = pymu.rel_import_module('pair_split_fifo', __file__)
PairSplitFifo = pair_split_fifo.PairSplitFifo
PairSplitIfc = pair_split_fifo.PairSplitIfc


class PairSplitTest(X.Entity):

  ARGS = dict(clock_frequency=100e6, width=8, depth=8, num_pairs=16)

  @X.hdl_process(kind=X.ROOT_PROCESS)
  def root(self):
    clock = pymu.rel_import_module('../examples/utils/clock', __file__)

    CLK = X.mkreg(X.BIT)
    clock.Clock(CLK=CLK, frequency=clock_frequency)

    RST_N = X.mkreg(X.BIT)

    self.ifc = PairSplitIfc(CLK, RST_N, width, depth)
    PairSplitFifo(IFC=self.ifc)

  @X.hdl_process(kind=X.INIT_PROCESS)
  def test_run(self):
    from pyxhdl import testbench as TB

    ifc = self.ifc

    RST_N = 0
    ifc.FLUSH = 0
    ifc.WUP = 0
    ifc.LUP = 0
    ifc.RUP = 0
    ifc.WDATA = 0

    TB.wait_rising(CLK)
    TB.wait_rising(CLK)
    RST_N = 1
    TB.wait_rising(CLK)

    # Scenario 1: left reads every cycle while right is paused, then the right
    # side catches up in a burst. Each half-word must arrive in pair order.
    for i in range(num_pairs):
      lval = (i + 1) & 0xFF
      rval = (i + 129) & 0xFF
      ifc.WUP = 1
      ifc.WDATA = lval | (rval << width)
      ifc.LUP = 1
      ifc.RUP = 0
      TB.wait_rising(CLK)

    ifc.WUP = 0
    ifc.LUP = 0
    TB.compare_value(ifc.LVALID, 1)
    TB.compare_value(ifc.RVALID, 1)

    for i in range(num_pairs):
      rval = (i + 129) & 0xFF
      TB.compare_value(ifc.RVALID, 1)
      TB.compare_value(ifc.RDOUT, rval)
      ifc.RUP = 1
      TB.wait_rising(CLK)

    ifc.RUP = 0
    TB.compare_value(ifc.LVALID, 0)
    TB.compare_value(ifc.RVALID, 0)

    # Scenario 2: both sides stall while data is held, then resume together.
    for i in range(4):
      ifc.WUP = 1
      ifc.WDATA = ((i + 17) & 0xFF) | (((i + 65) & 0xFF) << width)
      TB.wait_rising(CLK)
    ifc.WUP = 0

    held_l = 17
    held_r = 65
    for _ in range(3):
      TB.wait_rising(CLK)
      TB.compare_value(ifc.LDOUT, held_l)
      TB.compare_value(ifc.RDOUT, held_r)
      TB.compare_value(ifc.LVALID, 1)
      TB.compare_value(ifc.RVALID, 1)

    for i in range(4):
      TB.compare_value(ifc.LDOUT, (i + 17) & 0xFF)
      TB.compare_value(ifc.RDOUT, (i + 65) & 0xFF)
      ifc.LUP = 1
      ifc.RUP = 1
      TB.wait_rising(CLK)

    ifc.LUP = 0
    ifc.RUP = 0
    TB.compare_value(ifc.LVALID, 0)
    TB.compare_value(ifc.RVALID, 0)

    # Scenario 3: full-speed streaming, one pair accepted per cycle.
    for i in range(num_pairs):
      lval = (2 * i + 5) & 0xFF
      rval = (2 * i + 7) & 0xFF
      ifc.WUP = 1
      ifc.WDATA = lval | (rval << width)
      ifc.LUP = 1
      ifc.RUP = 1
      TB.wait_rising(CLK)

    ifc.WUP = 0
    ifc.LUP = 0
    ifc.RUP = 0
    TB.compare_value(ifc.WFULL, 0)

    # Scenario 4: truncation is flagged when one half is read before flush.
    ifc.WUP = 1
    ifc.WDATA = 0x5A | (0xA5 << width)
    TB.wait_rising(CLK)
    ifc.WUP = 0
    ifc.LUP = 1
    TB.wait_rising(CLK)
    ifc.LUP = 0

    ifc.FLUSH = 1
    TB.wait_rising(CLK)
    ifc.FLUSH = 0
    TB.wait_rising(CLK)
    TB.compare_value(ifc.TRUNC, 1)
    TB.compare_value(ifc.LVALID, 0)
    TB.compare_value(ifc.RVALID, 0)
    TB.compare_value(ifc.WSPACE, depth)

    XL.finish()


UNIT_TESTS = (PairSplitTest,)
