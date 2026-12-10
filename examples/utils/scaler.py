import pyxhdl as X
from pyxhdl import xlib as XL


class Scaler(X.Entity):
  """Scaling datapath feeding a wide and a narrow precision window.

  The input sample is scaled (S_DATA << shift) and the same result is
  presented on two windows: the wide window (W_*) at full precision, and
  the narrow window (N_*) quantized to narrow_width bits with round-half-up
  and saturation (N_CLIP marks the results which had to be clipped). Both
  windows carry a stable sequence number (*_SEQ) assigned at accept time.

  When OBS_EN is set, the narrow window is mirrored on the OBS_*
  observation outputs, and the main (wide) output goes through one extra
  pipeline stage (one extra cycle of latency, identical content).

  STAT_CLIP is a sticky clipping status flag, cleared via STAT_CLR.
  """

  PORTS = ('CLK, RST_N, '
           'S_VALID, S_DATA, =S_READY, '
           'W_READY, =W_VALID, =W_DATA, =W_SEQ, '
           'N_READY, =N_VALID, =N_DATA, =N_CLIP, =N_SEQ, '
           'OBS_EN, =OBS_VALID, =OBS_DATA, =OBS_CLIP, =OBS_SEQ, '
           'STAT_CLR, =STAT_CLIP')

  ARGS = dict(in_width=16,
              out_width=24,
              narrow_width=10,
              shift=4,
              qbits=8,
              seq_width=8)

  @X.hdl_process(kind=X.ROOT_PROCESS)
  def root(self):
    w_valid = X.mkreg(X.BIT)
    w_data = X.mkreg(X.Sint(out_width))
    w_seq = X.mkreg(X.Uint(seq_width))

    b_valid = X.mkreg(X.BIT)
    b_data = X.mkreg(X.Sint(out_width))
    b_seq = X.mkreg(X.Uint(seq_width))

    n_valid = X.mkreg(X.BIT)
    n_data = X.mkreg(X.Sint(narrow_width))
    n_clip = X.mkreg(X.BIT)
    n_seq = X.mkreg(X.Uint(seq_width))

    seq_ctr = X.mkreg(X.Uint(seq_width))
    stat_clip = X.mkreg(X.BIT)

    w_space = X.mkwire(X.BIT)
    b_drain = X.mkwire(X.BIT)
    b_space = X.mkwire(X.BIT)
    use_obs = X.mkwire(X.BIT)
    acc_space = X.mkwire(X.BIT)
    n_space = X.mkwire(X.BIT)
    accept = X.mkwire(X.BIT)

  @X.hdl_process(proc_mode='comb')
  def out_gen(self):
    w_space = (w_valid == 0) or (W_READY == 1)
    b_drain = (b_valid == 1) and w_space
    b_space = (b_valid == 0) or b_drain
    use_obs = (OBS_EN == 1) or (b_valid == 1)
    n_space = (n_valid == 0) or (N_READY == 1)

    if use_obs:
      acc_space = b_space
    else:
      acc_space = w_space

    if acc_space and n_space:
      S_READY = 1
    else:
      S_READY = 0

    accept = (S_VALID == 1) and acc_space and n_space

    W_VALID = w_valid
    W_DATA = w_data
    W_SEQ = w_seq

    N_VALID = n_valid
    N_DATA = n_data
    N_CLIP = n_clip
    N_SEQ = n_seq

    if (OBS_EN == 1) and (n_valid == 1):
      OBS_VALID = 1
    else:
      OBS_VALID = 0

    OBS_DATA = n_data
    OBS_CLIP = n_clip
    OBS_SEQ = n_seq

    STAT_CLIP = stat_clip

  @X.hdl_process(sens='+CLK')
  def run(self):
    half = (1 << (qbits - 1)) if qbits > 0 else 0
    rwidth = out_width + 1 - qbits
    hwidth = rwidth - narrow_width + 1
    hmask = 2**hwidth - 1
    nmax = 2**(narrow_width - 1) - 1
    nmin = -2**(narrow_width - 1)

    wide = X.mkwire(X.Sint(out_width))
    wide = XL.cast(S_DATA, X.Sint(out_width)) << shift

    rsum = X.mkwire(X.Sint(out_width + 1))
    rsum = XL.cast(wide, X.Sint(out_width + 1)) + half

    rnd = X.mkwire(X.Sint(rwidth))
    rnd = XL.cast(rsum[qbits:], X.Sint(rwidth))

    hibits = X.mkwire(X.Bits(hwidth))
    hibits = XL.cast(rnd[narrow_width - 1:], X.Bits(hwidth))

    clip = X.mkwire(X.BIT)
    ndata = X.mkwire(X.Sint(narrow_width))

    if (hibits != 0) and (hibits != hmask):
      clip = 1
      if rnd[-1] == 0:
        ndata = nmax
      else:
        ndata = nmin
    else:
      clip = 0
      ndata = rnd

    if RST_N != 1:
      w_valid = 0
      b_valid = 0
      n_valid = 0
      seq_ctr = 0
      stat_clip = 0
    else:
      if b_drain:
        w_valid = 1
        w_data = b_data
        w_seq = b_seq
      elif accept:
        if not use_obs:
          w_valid = 1
          w_data = wide
          w_seq = seq_ctr
      elif (w_valid == 1) and (W_READY == 1):
        w_valid = 0

      if accept:
        if use_obs:
          b_valid = 1
          b_data = wide
          b_seq = seq_ctr

        n_valid = 1
        n_data = ndata
        n_clip = clip
        n_seq = seq_ctr

        seq_ctr = seq_ctr + 1
      elif b_drain:
        b_valid = 0

      if not accept:
        if (n_valid == 1) and (N_READY == 1):
          n_valid = 0

      if accept and (clip == 1):
        stat_clip = 1
      elif STAT_CLR == 1:
        stat_clip = 0


class Test(X.Entity):

  ARGS = dict(clock_frequency=100e6) | Scaler.ARGS

  @X.hdl_process(kind=X.ROOT_PROCESS)
  def root(self):
    import py_misc_utils.utils as pyu

    from . import clock

    CLK = X.mkreg(X.BIT)

    clock.Clock(CLK=CLK,
                frequency=clock_frequency)

    RST_N = X.mkreg(X.BIT)

    S_VALID = X.mkreg(X.BIT)
    S_DATA = X.mkreg(X.Sint(in_width))
    S_READY = X.mkreg(X.BIT)

    W_READY = X.mkreg(X.BIT)
    W_VALID = X.mkreg(X.BIT)
    W_DATA = X.mkreg(X.Sint(out_width))
    W_SEQ = X.mkreg(X.Uint(seq_width))

    N_READY = X.mkreg(X.BIT)
    N_VALID = X.mkreg(X.BIT)
    N_DATA = X.mkreg(X.Sint(narrow_width))
    N_CLIP = X.mkreg(X.BIT)
    N_SEQ = X.mkreg(X.Uint(seq_width))

    OBS_EN = X.mkreg(X.BIT)
    OBS_VALID = X.mkreg(X.BIT)
    OBS_DATA = X.mkreg(X.Sint(narrow_width))
    OBS_CLIP = X.mkreg(X.BIT)
    OBS_SEQ = X.mkreg(X.Uint(seq_width))

    STAT_CLR = X.mkreg(X.BIT)
    STAT_CLIP = X.mkreg(X.BIT)

    Scaler(CLK=CLK,
           RST_N=RST_N,
           S_VALID=S_VALID,
           S_DATA=S_DATA,
           S_READY=S_READY,
           W_READY=W_READY,
           W_VALID=W_VALID,
           W_DATA=W_DATA,
           W_SEQ=W_SEQ,
           N_READY=N_READY,
           N_VALID=N_VALID,
           N_DATA=N_DATA,
           N_CLIP=N_CLIP,
           N_SEQ=N_SEQ,
           OBS_EN=OBS_EN,
           OBS_VALID=OBS_VALID,
           OBS_DATA=OBS_DATA,
           OBS_CLIP=OBS_CLIP,
           OBS_SEQ=OBS_SEQ,
           STAT_CLR=STAT_CLR,
           STAT_CLIP=STAT_CLIP,
           **pyu.mget(locals(), *Scaler.ARGS.keys(), as_dict=True))

  @X.hdl_process(kind=X.INIT_PROCESS)
  def test_run(self):
    import random

    from pyxhdl import xlib as XL
    from pyxhdl import testbench as TB

    rng = random.Random(20261211)

    imax = 2**(in_width - 1) - 1
    imin = -2**(in_width - 1)
    nmax = 2**(narrow_width - 1) - 1
    nmin = -2**(narrow_width - 1)
    half = (1 << (qbits - 1)) if qbits > 0 else 0
    lsb = 1 << qbits

    def smodel(v):
      wide = v << shift
      r = (wide + half) >> qbits
      clip = 1 if (r > nmax or r < nmin) else 0
      nval = min(nmax, max(nmin, r))
      if not clip:
        # The extra quantization error must be within one LSB.
        assert abs(nval * lsb - wide) <= lsb // 2, (v, wide, nval)
      return wide, nval, clip

    vectors = [0, 1, -1, 8, 24, 100, -100, 123, -456,
               8183, 8184, 8185, -8193, -8200, -8300,
               20000, -20000, imax, imin, imax // 2, imin // 2]
    vectors += [rng.randint(imin, imax) for _ in range(8)]

    RST_N = 0
    S_VALID = 0
    S_DATA = 0
    W_READY = 1
    N_READY = 1
    OBS_EN = 0
    STAT_CLR = 0

    TB.wait_rising(CLK)
    TB.wait_rising(CLK)

    RST_N = 1

    TB.wait_rising(CLK)

    seq = 0

    # Serial valid inputs, no backpressure: full throughput (S_READY stays
    # 1), one item per cycle, outputs one cycle after accept.
    for i, v in enumerate(vectors):
      wide, nval, clip = smodel(v)

      S_DATA = v
      S_VALID = 1

      if i > 0:
        pwide, pnval, pclip = smodel(vectors[i - 1])

        TB.compare_value(W_VALID, 1)
        TB.compare_value(W_DATA, pwide)
        TB.compare_value(W_SEQ, seq - 1)
        TB.compare_value(N_VALID, 1)
        TB.compare_value(N_DATA, pnval)
        TB.compare_value(N_CLIP, pclip)
        TB.compare_value(N_SEQ, seq - 1)
        TB.compare_value(OBS_VALID, 0)

      TB.compare_value(S_READY, 1, msg=f' : burst i={i}')

      TB.wait_rising(CLK)

      seq += 1

    S_VALID = 0

    pwide, pnval, pclip = smodel(vectors[-1])
    TB.compare_value(W_VALID, 1)
    TB.compare_value(W_DATA, pwide)
    TB.compare_value(W_SEQ, seq - 1)
    TB.compare_value(N_VALID, 1)
    TB.compare_value(N_DATA, pnval)
    TB.compare_value(N_CLIP, pclip)
    TB.compare_value(N_SEQ, seq - 1)

    TB.wait_rising(CLK)

    TB.compare_value(W_VALID, 0)
    TB.compare_value(N_VALID, 0)

    # Wide window stall: sign, value and status must be held while waiting,
    # and S_READY pushback has its own reason (window full, not draining).
    v = vectors[3]
    wide, nval, clip = smodel(v)

    W_READY = 0
    S_DATA = v
    S_VALID = 1

    TB.wait_rising(CLK)

    S_VALID = 0

    TB.compare_value(W_VALID, 1)
    TB.compare_value(W_DATA, wide)
    TB.compare_value(W_SEQ, seq)
    TB.compare_value(S_READY, 0)

    TB.wait_rising(CLK)

    TB.compare_value(W_VALID, 1)
    TB.compare_value(W_DATA, wide)
    TB.compare_value(W_SEQ, seq)
    TB.compare_value(S_READY, 0)

    # A new input presented while the window is stalled waits for its own
    # reason; the held result keeps its content (and rounding) untouched.
    v2 = vectors[4]
    wide2, nval2, clip2 = smodel(v2)

    S_DATA = v2
    S_VALID = 1

    TB.wait_rising(CLK)

    TB.compare_value(W_VALID, 1)
    TB.compare_value(W_DATA, wide)
    TB.compare_value(W_SEQ, seq)
    TB.compare_value(S_READY, 0)

    W_READY = 1

    TB.wait_rising(CLK)

    S_VALID = 0

    TB.compare_value(W_VALID, 1)
    TB.compare_value(W_DATA, wide2)
    TB.compare_value(W_SEQ, seq + 1)

    TB.wait_rising(CLK)

    TB.compare_value(W_VALID, 0)

    seq += 2

    # Narrow window read very late: the wide window completes independently,
    # the sticky status stays readable, and the held narrow result keeps its
    # own rounding. The error does not propagate to the next item.
    vc = 20000
    widec, nvalc, clipc = smodel(vc)

    N_READY = 0
    S_DATA = vc
    S_VALID = 1

    TB.wait_rising(CLK)

    S_VALID = 0

    TB.compare_value(W_VALID, 1)
    TB.compare_value(W_DATA, widec)
    TB.compare_value(N_VALID, 1)
    TB.compare_value(N_DATA, nvalc)
    TB.compare_value(N_CLIP, 1)
    TB.compare_value(STAT_CLIP, 1)

    TB.wait_rising(CLK)

    TB.compare_value(W_VALID, 0)
    TB.compare_value(N_VALID, 1)
    TB.compare_value(N_DATA, nvalc)
    TB.compare_value(N_CLIP, 1)
    TB.compare_value(STAT_CLIP, 1)

    v5 = vectors[5]
    wide5, nval5, clip5 = smodel(v5)

    S_DATA = v5
    S_VALID = 1

    TB.compare_value(S_READY, 0)

    TB.wait_rising(CLK)

    TB.compare_value(S_READY, 0)
    TB.compare_value(N_DATA, nvalc)
    TB.compare_value(N_CLIP, 1)

    N_READY = 1

    TB.wait_rising(CLK)

    S_VALID = 0

    TB.compare_value(N_VALID, 1)
    TB.compare_value(N_DATA, nval5)
    TB.compare_value(N_CLIP, clip5)
    TB.compare_value(N_SEQ, seq + 1)
    TB.compare_value(W_VALID, 1)
    TB.compare_value(W_DATA, wide5)
    TB.compare_value(STAT_CLIP, 1)

    TB.wait_rising(CLK)

    STAT_CLR = 1

    TB.wait_rising(CLK)

    STAT_CLR = 0

    TB.compare_value(STAT_CLIP, 0)

    seq += 2

    # Observation mode: enabling the observation of the other window adds
    # exactly one cycle of latency to the main output, content unchanged.
    v6 = vectors[6]
    wide6, nval6, clip6 = smodel(v6)

    OBS_EN = 1
    S_DATA = v6
    S_VALID = 1

    TB.wait_rising(CLK)

    S_VALID = 0

    TB.compare_value(W_VALID, 0)
    TB.compare_value(N_VALID, 1)
    TB.compare_value(N_DATA, nval6)
    TB.compare_value(N_CLIP, clip6)
    TB.compare_value(OBS_VALID, 1)
    TB.compare_value(OBS_DATA, nval6)
    TB.compare_value(OBS_CLIP, clip6)
    TB.compare_value(OBS_SEQ, seq)

    TB.wait_rising(CLK)

    TB.compare_value(W_VALID, 1)
    TB.compare_value(W_DATA, wide6)
    TB.compare_value(W_SEQ, seq)
    TB.compare_value(N_VALID, 0)

    TB.wait_rising(CLK)

    TB.compare_value(W_VALID, 0)

    OBS_EN = 0

    seq += 1

    # Random data with per-item observation toggling: already established
    # outputs are never republished with different content.
    for i in range(12):
      v = vectors[rng.randrange(len(vectors))]
      wide, nval, clip = smodel(v)
      obs = i % 2

      OBS_EN = obs
      S_DATA = v
      S_VALID = 1

      TB.wait_rising(CLK)

      S_VALID = 0

      TB.compare_value(N_VALID, 1)
      TB.compare_value(N_DATA, nval)
      TB.compare_value(N_CLIP, clip)
      TB.compare_value(N_SEQ, seq)

      if obs:
        TB.compare_value(W_VALID, 0)
        TB.compare_value(OBS_VALID, 1)
        TB.compare_value(OBS_DATA, nval)
        TB.compare_value(OBS_CLIP, clip)
        TB.compare_value(OBS_SEQ, seq)

        TB.wait_rising(CLK)

        TB.compare_value(N_VALID, 0)
      else:
        TB.compare_value(OBS_VALID, 0)

      TB.compare_value(W_VALID, 1)
      TB.compare_value(W_DATA, wide)
      TB.compare_value(W_SEQ, seq)

      TB.wait_rising(CLK)

      TB.compare_value(W_VALID, 0)
      TB.compare_value(N_VALID, 0)

      seq += 1

    XL.finish()


UNIT_TESTS = (Test,)
