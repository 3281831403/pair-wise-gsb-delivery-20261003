"""Cycle-accurate software reference for the PairSplitFifo RTL.

Mirrors the generated Verilog: N+1 bit wrap-around counters (low N bits index
the storage) and combinational free space derived from the slower reader's lag.
Counters wrap modulo 2*depth exactly like the hardware registers.
"""


class PairSplitModel:

  def __init__(self, width, depth):
    assert depth & (depth - 1) == 0, 'depth must be a power of two'
    self.width = width
    self.depth = depth
    self.mod = 2 * depth
    self.half_mask = (1 << width) - 1
    self.reset()

  def reset(self):
    self.mem = [0] * self.depth
    self.wcnt = 0
    self.lcnt = 0
    self.rcnt = 0
    self.trunc = 0
    self._refresh_outputs()

  def _decode(self, word):
    return word & self.half_mask, (word >> self.width) & self.half_mask

  def _refresh_outputs(self):
    """Combinational view from the current counter state (RTL assigns)."""
    l_lag = (self.wcnt - self.lcnt) % self.mod
    r_lag = (self.wcnt - self.rcnt) % self.mod
    max_lag = max(l_lag, r_lag)
    self.wspace = self.depth - max_lag
    self.wfull = 1 if max_lag == self.depth else 0
    self.lvalid = 1 if self.lcnt != self.wcnt else 0
    self.rvalid = 1 if self.rcnt != self.wcnt else 0
    self.lout = self._decode(self.mem[self.lcnt % self.depth])[0]
    self.rout = self._decode(self.mem[self.rcnt % self.depth])[1]

  def drive(self, wup, lup, rup, wdata, flush=0, reset_n=1):
    if not reset_n:
      self.reset()
      return self.outputs()

    lpop = lup & self.lvalid
    rpop = rup & self.rvalid
    push = wup & (0 if self.wfull else 1)

    visible = self.outputs()  # pre-edge pin-level word

    if flush:
      self.trunc = 1 if self.lcnt != self.rcnt else 0
      self.wcnt = self.lcnt = self.rcnt = 0
    else:
      self.trunc = 0
      if push:
        self.mem[self.wcnt % self.depth] = wdata
        self.wcnt = (self.wcnt + 1) % self.mod
      if lpop:
        self.lcnt = (self.lcnt + 1) % self.mod
      if rpop:
        self.rcnt = (self.rcnt + 1) % self.mod

    self._refresh_outputs()
    return visible

  def outputs(self):
    return dict(
      LDOUT=self.lout,
      RDOUT=self.rout,
      LVALID=self.lvalid,
      RVALID=self.rvalid,
      WFULL=self.wfull,
      WSPACE=self.wspace,
      TRUNC=self.trunc,
    )

  @property
  def free_slots(self):
    return self.wspace
