import py_misc_utils.assert_checks as tas

import pyxhdl as X
from pyxhdl import xlib as XL


class DdrAssembler(X.Entity):
  # DH is captured on the rising CLK edge, DL on the falling edge. The two
  # halves captured within one input clock period are merged into one word.
  #
  # CONN identifies the link configuration feeding the data. It is frozen on
  # the rising edge together with DH, so a configuration switch that happens
  # between the two edges never affects the word being assembled: every emitted
  # word carries the configuration of the complete dual-edge capture it came
  # from.
  #
  # Every internal register has a single driving edge, so synthesis produces no
  # latches and no multi-driven signals:
  #   * capture_lo (rising)  - freezes the first half and the configuration, and
  #                            raises capture_pending while the second half is
  #                            being awaited;
  #   * capture_hi (falling) - freezes the complete word plus its configuration
  #                            and raises word_ready, a level flag the rising
  #                            edge clears once the word is enqueued;
  #   * skid_run  (rising)   - two-entry skid buffer toward the reader.
  #
  # DV marks that DH/CONN on a rising edge carry a real first half of a new
  # dual-edge capture; READY tells the upstream link whether that capture can
  # be accepted. RDEN is the reader taking the head word. A paused reader can
  # never force an overflow, and a fully collected word is never lost. Outputs
  # are always driven: an empty buffer simply shows TVALID=0, never X or a
  # latched value.
  PORTS = ('CLK=bit, RST_N=bit, DH, DL, CONN=bit, DV=bit, RDEN=bit, '
           '=READY=bit, =WDATA, =WCONN=bit, =TVALID=bit')
  ARGS = dict(half_width=8)

  @X.hdl_process(kind=X.ROOT_PROCESS)
  def root(self):
    tas.check(half_width > 0, msg=f'half_width must be positive: {half_width}')

    half_dtype = X.Bits(half_width)
    word_dtype = X.Bits(2 * half_width)

    # Rising-edge domain.
    half_lo = X.mkreg(half_dtype)
    start_conn = X.mkreg(X.BIT)
    capture_pending = X.mkreg(X.BIT)

    # Falling-edge domain: complete word frozen until the skid consumes it.
    hi_lo = X.mkreg(half_dtype)
    half_hi = X.mkreg(half_dtype)
    hi_conn = X.mkreg(X.BIT)
    word_ready = X.mkreg(X.BIT)

    # Two-entry skid buffer (rising-edge domain).
    head_valid = X.mkreg(X.BIT)
    head_data = X.mkreg(word_dtype)
    head_conn = X.mkreg(X.BIT)
    skid_valid = X.mkreg(X.BIT)
    skid_data = X.mkreg(word_dtype)
    skid_conn = X.mkreg(X.BIT)

    # Finite acceptance bound. In flight there can be at most one half capture
    # (capture_pending), one frozen complete word (word_ready) and the two skid
    # slots. A new first half is accepted (DV & READY) only when no capture is
    # pending, no completed word is waiting and a skid slot is free. This
    # reserves room for the in-flight word, so backpressure stops acceptance
    # before any fully collected word could be dropped, while steady flow stays
    # at one word per input period (the head drains on the same rising edge that
    # accepts the next capture).
    occupancy = X.mkwire(X.Uint(2))
    occupancy = (0 @ head_valid) + (0 @ skid_valid)
    READY = ((capture_pending | word_ready) == 0) & (occupancy <= 1)

    # Explicit valid/invalid outputs; never X, never a latch.
    TVALID = head_valid
    WDATA = head_data
    WCONN = head_conn

  @X.hdl_process(sens='+CLK')
  def skid_run(self):
    push = word_ready
    # Popping only frees the head and is independent of upstream READY.
    pop = head_valid & RDEN

    if RST_N != 1:
      head_valid = 0
      head_conn = 0
      skid_valid = 0
      skid_conn = 0
      word_ready = 0
    else:
      if pop:
        head_valid = skid_valid
        head_data = skid_data
        head_conn = skid_conn
        skid_valid = 0

      if push:
        # READY guarantees a free entry. Only falling-edge-frozen state is
        # used, keeping both halves and the configuration of one word tied to
        # the same complete dual-edge capture.
        if head_valid == 0:
          head_valid = 1
          head_data = half_hi @ hi_lo
          head_conn = hi_conn
        elif pop:
          head_valid = 1
          head_data = half_hi @ hi_lo
          head_conn = hi_conn
        else:
          skid_valid = 1
          skid_data = half_hi @ hi_lo
          skid_conn = hi_conn

        word_ready = 0

  @X.hdl_process(sens='+CLK')
  def capture_lo(self):
    if RST_N != 1:
      # A reset after the first half invalidates the partial assembly: the
      # stale half can never be joined to a half from a new configuration.
      capture_pending = 0
      start_conn = 0
      half_lo = 0
    elif READY & DV:
      # First edge of a complete dual-edge capture. Freeze the configuration so
      # an in-between reorder cannot swap the word being built.
      half_lo = DH
      start_conn = CONN
      capture_pending = 1
    else:
      capture_pending = 0

  @X.hdl_process(sens='-CLK')
  def capture_hi(self):
    if RST_N != 1:
      hi_lo = 0
      half_hi = 0
      hi_conn = 0
      word_ready = 0
    elif capture_pending:
      # Second edge: combine only with the half from the same capture window.
      # Without an accepted first half (READY was low) no completion is raised.
      hi_lo = half_lo
      half_hi = DL
      hi_conn = start_conn
      word_ready = 1


class Test(X.Entity):

  ARGS = dict(clock_frequency=100e6,
              num_tests=40) | DdrAssembler.ARGS

  @X.hdl_process(kind=X.ROOT_PROCESS)
  def root(self):
    import py_misc_utils.utils as pyu

    from . import clock

    CLK = X.mkreg(X.BIT)

    clock.Clock(CLK=CLK,
                frequency=clock_frequency)

    RST_N = X.mkreg(X.BIT)
    DH = X.mkreg(X.Bits(half_width))
    DL = X.mkreg(X.Bits(half_width))
    CONN = X.mkreg(X.BIT)
    DV = X.mkreg(X.BIT)
    RDEN = X.mkreg(X.BIT)
    READY = X.mkreg(X.BIT)
    WDATA = X.mkreg(X.Bits(2 * half_width))
    WCONN = X.mkreg(X.BIT)
    TVALID = X.mkreg(X.BIT)

    DdrAssembler(CLK=CLK,
                 RST_N=RST_N,
                 DH=DH,
                 DL=DL,
                 CONN=CONN,
                 DV=DV,
                 RDEN=RDEN,
                 READY=READY,
                 WDATA=WDATA,
                 WCONN=WCONN,
                 TVALID=TVALID,
                 **pyu.mget(locals(), *DdrAssembler.ARGS.keys(), as_dict=True))

  @X.hdl_process(kind=X.INIT_PROCESS)
  def test_run(self):
    import random

    from pyxhdl import testbench as TB

    half_mask = 2**half_width - 1

    RST_N = 0
    DH = 0
    DL = 0
    CONN = 0
    DV = 0
    RDEN = 0

    TB.wait_rising(CLK)
    RST_N = 1
    TB.wait_rising(CLK)

    def wait_ready():
      TB.wait_until(CLK, READY == 1)

    def feed_word(lo, hi, conn, conn_at_fall=None):
      wait_ready()
      DH = lo
      CONN = conn
      DV = 1
      TB.wait_rising(CLK)
      DL = hi
      if conn_at_fall is not None:
        CONN = conn_at_fall
      TB.wait_falling(CLK)
      DV = 0

    def drain_word(expected, conn):
      TB.wait_until(CLK, TVALID == 1)
      TB.compare_value(WDATA, expected)
      TB.compare_value(WCONN, conn)
      RDEN = 1
      TB.wait_rising(CLK)
      RDEN = 0

    # Fixed order, continuous flow: one assembled word per input period.
    for i in range(num_tests):
      lo = random.randint(0, half_mask)
      # Periodically use identical halves: validity must not depend on the
      # data being distinguishable.
      hi = lo if i % 7 == 0 else random.randint(0, half_mask)
      conn = i & 1

      feed_word(lo, hi, conn)
      drain_word((hi << half_width) | lo, conn)

    # A configuration switch between the two edges must not alter the word
    # being assembled: the delivered word keeps the rising-edge configuration.
    for i in range(num_tests):
      lo = random.randint(0, half_mask)
      hi = random.randint(0, half_mask)
      conn = i & 1

      feed_word(lo, hi, conn, conn_at_fall=1 - conn)
      drain_word((hi << half_width) | lo, conn)

    # Reset after the first half invalidates the partial capture; the next clean
    # window must yield only halves from the new configuration.
    for i in range(num_tests):
      wait_ready()
      DH = random.randint(0, half_mask)
      CONN = i & 1
      DV = 1
      TB.wait_rising(CLK)

      RST_N = 0
      DV = 0
      TB.wait_falling(CLK)
      TB.wait_rising(CLK)
      RST_N = 1
      TB.wait_rising(CLK)

      lo = random.randint(0, half_mask)
      hi = random.randint(0, half_mask)
      conn = 1 - (i & 1)

      feed_word(lo, hi, conn)
      drain_word((hi << half_width) | lo, conn)

    XL.finish()


UNIT_TESTS = (Test,)
