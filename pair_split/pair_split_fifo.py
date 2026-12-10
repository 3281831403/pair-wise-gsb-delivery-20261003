import py_misc_utils.num_utils as pynu

import pyxhdl as X


class PairSplitIfc(X.Interface):

  PORT = ('CLK, RST_N, FLUSH, WUP, WDATA, LUP, RUP, '
          '=LDOUT, =RDOUT, =LVALID, =RVALID, =WFULL, =WSPACE, =TRUNC')

  def __init__(self, clk, reset, width, depth):
    addr_size = pynu.address_bits(depth)
    fdepth = 2 ** addr_size

    super().__init__('PairSplit',
                     width=width,
                     depth=fdepth,
                     addr_size=addr_size)
    self.mkfield('CLK', clk)
    self.mkfield('RST_N', reset)
    self.mkfield('FLUSH', X.BIT)
    self.mkfield('WUP', X.BIT)
    self.mkfield('LUP', X.BIT)
    self.mkfield('RUP', X.BIT)
    self.mkfield('WDATA', X.Bits(2 * width))
    self.mkfield('LDOUT', X.Bits(width))
    self.mkfield('RDOUT', X.Bits(width))
    self.mkfield('LVALID', X.BIT)
    self.mkfield('RVALID', X.BIT)
    self.mkfield('WFULL', X.BIT)
    self.mkfield('WSPACE', X.Uint(addr_size + 1))
    self.mkfield('TRUNC', X.BIT)


class PairSplitFifo(X.Entity):

  PORTS = f'*IFC:{__name__}.PairSplitIfc.PORT'

  @X.hdl_process(kind=X.ROOT_PROCESS)
  def root(self):
    psize = IFC.addr_size + 1

    # One storage slot per accepted pair: the wide word is kept once, and each
    # side indexes it through its own read pointer (no duplicated storage).
    mem = X.mkreg(X.mkarray(IFC.WDATA.dtype, IFC.depth))

    # N+1 bit counters: low N bits address mem, the extra bit disambiguates
    # empty vs full across wrap-arounds. They are the only sequential state.
    wcnt = X.mkreg(X.Uint(psize))
    lcnt = X.mkreg(X.Uint(psize))
    rcnt = X.mkreg(X.Uint(psize))

    lpop = X.mkwire(X.BIT)
    rpop = X.mkwire(X.BIT)
    push = X.mkwire(X.BIT)
    l_lag = X.mkwire(X.Uint(psize))
    r_lag = X.mkwire(X.Uint(psize))
    max_lag = X.mkwire(X.Uint(psize))

    # Independent reads: advance only while popping a genuinely valid word, so
    # a stalled side can never re-consume the same half-word.
    lpop = IFC.LUP & IFC.LVALID
    rpop = IFC.RUP & IFC.RVALID

    # Ring distance from each reader to the writer. With the extra wrap bit the
    # unsigned subtraction gives the exact lag even after a counter wraps.
    l_lag = wcnt - lcnt
    r_lag = wcnt - rcnt

    # A slot stays allocated until BOTH readers pass it, so occupancy is the
    # lag of the slower reader. Free space is derived combinationally, which
    # makes a same-cycle pop of both halves release exactly one slot and keeps
    # the reported space honest while one side is stalled.
    max_lag = l_lag if l_lag >= r_lag else r_lag
    IFC.WSPACE = IFC.depth - max_lag
    IFC.WFULL = 1 if max_lag == IFC.depth else 0

    # Explicit back-pressure: a push is accepted only with a free slot.
    push = IFC.WUP & ~IFC.WFULL

    # FWFT validity: a side has data until its counter reaches the writer.
    IFC.LVALID = 1 if lcnt != wcnt else 0
    IFC.RVALID = 1 if rcnt != wcnt else 0

    IFC.LDOUT = mem[lcnt[: IFC.addr_size]][0: IFC.width]
    IFC.RDOUT = mem[rcnt[: IFC.addr_size]][IFC.width: ]

  @X.hdl_process(sens='+IFC.CLK')
  def write(self):
    if push == 1:
      mem[wcnt[: IFC.addr_size]] = IFC.WDATA

  @X.hdl_process(sens='+IFC.CLK')
  def seq(self):
    if IFC.RST_N != 1:
      wcnt = 0
      lcnt = 0
      rcnt = 0
      IFC.TRUNC = 0
    elif IFC.FLUSH == 1:
      # A pair is truncated when exactly one half-word was consumed while the
      # other was still waiting. Flush always releases every slot.
      IFC.TRUNC = 1 if lcnt != rcnt else 0
      wcnt = 0
      lcnt = 0
      rcnt = 0
    else:
      IFC.TRUNC = 0

      if push == 1:
        wcnt = wcnt + 1

      if lpop == 1:
        lcnt = lcnt + 1

      if rpop == 1:
        rcnt = rcnt + 1
