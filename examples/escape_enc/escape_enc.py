"""Byte-stuffing escape encoder with two-stage escape output.

Protocol (PPP/HDLC style):
  - ESC (0x7D) and FLAG (0x7E) are reserved byte values which must never
    appear on the wire as-is.
  - An input byte equal to ESC or FLAG is emitted as two wire bytes:
    ESC followed by (byte XOR 0x20). The escape marker ESC itself is a
    legal input value and is escaped like any other reserved byte, so the
    original frame content can always be recovered by inverting the
    protocol on the received byte stream.
  - A frame ends (M_LAST) only on the last wire byte belonging to the
    frame; when the last input byte is escaped, the end-of-frame is
    declared only when the *second* escape byte is actually taken by the
    downstream (M_VALID && M_READY && M_LAST).

Implementation notes:
  - Plain (non-escaped) bytes flow combinationally from S_* to M_*:
    one byte per cycle, no bubbles, when the downstream keeps M_READY=1.
  - Escaped bytes take exactly the two wire cycles they need; S_READY is
    deasserted while the second byte is presented, so backpressure is
    applied per actual wire byte. No frame buffer is used: the whole
    encoder state is 10 flip-flops (1 state bit, 8 saved data bits,
    1 saved last bit).
  - After the first byte of an escape pair is accepted, the second byte
    (and its M_LAST) is held in registers, so the downstream may stall
    for an arbitrary number of cycles without data corruption.
"""

import random

import pyxhdl as X
from pyxhdl import xlib as XL

ESC = 0x7D
FLAG = 0x7E
XORMASK = 0x20


class EscapeEnc(X.Entity):

  PORTS = ('CLK=bit, RST_N=bit,'
           ' S_DATA, S_VALID=bit, =S_READY=bit, S_LAST=bit,'
           ' =M_DATA, =M_VALID=bit, M_READY=bit, =M_LAST=bit')

  ARGS = dict(esc=ESC, flag=FLAG, xormask=XORMASK)

  @X.hdl_process(sens='+CLK')
  def seq(self):
    esc2 = X.mkvreg(X.BIT, 0)
    saved = X.mkvreg(X.Bits(8), 0)
    saved_last = X.mkvreg(X.BIT, 0)

    if RST_N == 0:
      esc2 = 0
      saved = 0
      saved_last = 0
    else:
      if esc2 == 1:
        if M_READY == 1:
          esc2 = 0
      else:
        if (S_VALID == 1) & (M_READY == 1) & ((S_DATA == esc) | (S_DATA == flag)):
          esc2 = 1
          saved = S_DATA ^ xormask
          saved_last = S_LAST

  @X.hdl_process(proc_mode='comb')
  def comb(self):
    if esc2 == 1:
      S_READY = 0
      M_VALID = 1
      M_DATA = saved
      M_LAST = saved_last
    else:
      S_READY = M_READY
      M_VALID = S_VALID
      if (S_DATA == esc) | (S_DATA == flag):
        M_DATA = esc
        M_LAST = 0
      else:
        M_DATA = S_DATA
        M_LAST = S_LAST


#
# Golden model and stimulus generation (pure Python, evaluated at HDL
# generation time).
#

def wire_encode(frames):
  wire = []
  for frame in frames:
    for i, byte in enumerate(frame):
      last = 1 if i == len(frame) - 1 else 0
      if byte in (ESC, FLAG):
        wire.append((ESC, 0))
        wire.append((byte ^ XORMASK, last))
      else:
        wire.append((byte, last))

  return wire


def wire_decode(wire):
  frames = []
  frame = []
  i = 0
  while i < len(wire):
    byte, last = wire[i]
    if byte == ESC:
      assert last == 0, 'escape marker must not declare end-of-frame'
      nbyte, nlast = wire[i + 1]
      frame.append(nbyte ^ XORMASK)
      last = nlast
      i += 2
    else:
      assert byte != FLAG, 'reserved byte leaked onto the wire'
      frame.append(byte)
      i += 1

    if last:
      frames.append(frame)
      frame = []

  assert not frame, 'unterminated frame on the wire'

  return frames


def make_frames(seed, rand_frames):
  frames = [
    [0x01, 0x02, 0x03],                 # plain stream, no escapes
    [0x11, FLAG, 0x22],                 # reserved byte in the middle
    [0x21, 0x22, FLAG],                 # reserved byte exactly at frame end
    [0x31, 0x32, ESC],                  # escape marker value at frame end
    [ESC],                              # single-byte frame, escaped
    [FLAG],                             # single-byte frame, reserved
    [ESC, FLAG, ESC, FLAG],             # consecutive escape segments
    [0x55],                             # single plain byte
  ]

  rnd = random.Random(seed)
  for _ in range(rand_frames):
    size = rnd.randint(1, 12)
    frame = []
    for _ in range(size):
      if rnd.random() < 0.35:
        frame.append(rnd.choice((ESC, FLAG)))
      else:
        frame.append(rnd.randint(0, 255))

    frames.append(frame)

  return frames


def make_cycles(frames, seed, directed_stalls=4, tail=8):
  rnd = random.Random(seed + 1)

  stream = []
  for frame in frames:
    for i, byte in enumerate(frame):
      stream.append((byte, 1 if i == len(frame) - 1 else 0))

  cycles = []
  esc2 = False
  idx = 0
  stall = 0
  while idx < len(stream) or esc2:
    if idx < len(stream):
      sdata, slast = stream[idx]
      svalid = 1
      if not esc2 and rnd.random() < 0.08:
        svalid = 0
    else:
      sdata, slast, svalid = 0, 0, 0

    if stall > 0:
      mready = 0
      stall -= 1
    else:
      mready = 0 if rnd.random() < 0.15 else 1

    cycles.append((svalid, sdata, slast, mready))

    if esc2:
      if mready == 1:
        esc2 = False
    elif svalid == 1 and mready == 1:
      if sdata in (ESC, FLAG):
        esc2 = True
        # Directed backpressure: stall the downstream right after the
        # first byte of an escape pair has been accepted, so the second
        # byte must be held (and kept stable) for several cycles.
        if directed_stalls > 0:
          stall = rnd.randint(1, 4)
          directed_stalls -= 1

      idx += 1

  for _ in range(tail):
    cycles.append((0, 0, 0, 1))

  return cycles


def run_model(cycles):
  esc2 = 0
  saved = 0
  saved_last = 0
  exp = []
  for svalid, sdata, slast, mready in cycles:
    if esc2:
      entry = dict(sready=0, mvalid=1, mdata=saved, mlast=saved_last)
    else:
      if sdata in (ESC, FLAG):
        mdata, mlast = ESC, 0
      else:
        mdata, mlast = sdata, slast

      entry = dict(sready=mready, mvalid=svalid, mdata=mdata, mlast=mlast)

    exp.append(entry)

    if esc2:
      if mready == 1:
        esc2 = 0
    elif svalid == 1 and mready == 1 and sdata in (ESC, FLAG):
      esc2, saved, saved_last = 1, sdata ^ XORMASK, slast

  return exp


class TbData:

  def __init__(self, seed, rand_frames):
    frames = make_frames(seed, rand_frames)
    wire = wire_encode(frames)

    # The protocol must be invertible: the original frame content has to
    # be recoverable from the wire bytes alone.
    assert wire_decode(wire) == frames

    # One leading cycle with idle inputs: the DUT is still in reset.
    model_in = [(0, 0, 0, 0)] + make_cycles(frames, seed)
    exp = run_model(model_in)

    # Cross-check the model accepts against the expected wire stream.
    accepts = []
    for (svalid, sdata, slast, mready), entry in zip(model_in, exp):
      if entry['mvalid'] == 1 and mready == 1:
        accepts.append((entry['mdata'], entry['mlast']))

    assert accepts == wire
    assert exp[-1]['mvalid'] == 0, 'stream not drained by the tail cycles'

    self.frames = frames
    self.wire = wire
    self.cycles = model_in[1:]
    self.exp = exp
    self.ncyc = len(exp)
    self.nwire = len(wire)
    self.nin = sum(len(frame) for frame in frames)
    self.nframes = len(frames)


class EscapeEncTb(X.Entity):
  """Self-checking testbench: compares the serialized wire bytes, the
  end-of-frame positions and the actual acceptance history (S_READY /
  M_VALID per cycle) against the golden model."""

  PORTS = tuple()
  ARGS = dict(seed=19, rand_frames=12)

  def __init__(self, **kwargs):
    super().__init__(**kwargs)
    self.tb = TbData(self.kwargs['seed'], self.kwargs['rand_frames'])

  @X.hdl_process(kind=X.ROOT_PROCESS)
  def root(self):
    CLK = X.mkvreg(X.BIT, 0)
    RST_N = X.mkvreg(X.BIT, 0)
    S_DATA = X.mkvreg(X.Bits(8), 0)
    S_VALID = X.mkvreg(X.BIT, 0)
    S_LAST = X.mkvreg(X.BIT, 0)
    M_READY = X.mkvreg(X.BIT, 0)
    S_READY = X.mkwire(X.BIT)
    M_DATA = X.mkwire(X.Bits(8))
    M_VALID = X.mkwire(X.BIT)
    M_LAST = X.mkwire(X.BIT)

    EscapeEnc(CLK=CLK, RST_N=RST_N,
              S_DATA=S_DATA, S_VALID=S_VALID, S_READY=S_READY, S_LAST=S_LAST,
              M_DATA=M_DATA, M_VALID=M_VALID, M_READY=M_READY, M_LAST=M_LAST)

  @X.hdl_process(kind=X.INIT_PROCESS)
  def init(self):
    tb = self.tb
    exp_sready = X.mkreg(X.mkarray(X.BIT, tb.ncyc))
    exp_mvalid = X.mkreg(X.mkarray(X.BIT, tb.ncyc))
    exp_mdata = X.mkreg(X.mkarray(X.UINT8, tb.nwire))
    exp_mlast = X.mkreg(X.mkarray(X.BIT, tb.nwire))

    for i, entry in enumerate(tb.exp):
      exp_sready[i] = entry['sready']
      exp_mvalid[i] = entry['mvalid']

    for i, (mdata, mlast) in enumerate(tb.wire):
      exp_mdata[i] = mdata
      exp_mlast[i] = mlast

  @X.hdl_process(kind=X.INIT_PROCESS)
  def clkgen(self):
    tb = self.tb
    for _ in range(tb.ncyc + 20):
      XL.wait_for(X.parse_time('5ns'))
      CLK = 1
      XL.wait_for(X.parse_time('5ns'))
      CLK = 0

  @X.hdl_process(sens='-CLK')
  def mon(self):
    tb = self.tb
    cyc = X.mkvreg(X.Uint(16), 0)
    midx = X.mkvreg(X.Uint(16), 0)
    sidx = X.mkvreg(X.Uint(16), 0)
    mends = X.mkvreg(X.Uint(16), 0)

    if RST_N == 0:
      cyc = 0
      midx = 0
      sidx = 0
      mends = 0
    else:
      if cyc < tb.ncyc:
        if S_READY != exp_sready[cyc]:
          XL.report('S_READY mismatch: cyc={cyc} got={got}',
                    severity=XL.ERROR, cyc=cyc, got=S_READY)

        if M_VALID != exp_mvalid[cyc]:
          XL.report('M_VALID mismatch: cyc={cyc} got={got}',
                    severity=XL.ERROR, cyc=cyc, got=M_VALID)

        if (M_VALID == 1) & (midx < tb.nwire):
          if M_DATA != exp_mdata[midx]:
            XL.report('M_DATA mismatch: cyc={cyc} midx={midx} got={got}',
                      severity=XL.ERROR, cyc=cyc, midx=midx, got=M_DATA)

          if M_LAST != exp_mlast[midx]:
            XL.report('M_LAST mismatch: cyc={cyc} midx={midx} got={got}',
                      severity=XL.ERROR, cyc=cyc, midx=midx, got=M_LAST)

      if (M_VALID == 1) & (M_READY == 1):
        midx = midx + 1
        if M_LAST == 1:
          mends = mends + 1

      if (S_VALID == 1) & (S_READY == 1):
        sidx = sidx + 1

      cyc = cyc + 1

  @X.hdl_process(kind=X.INIT_PROCESS)
  def stim(self):
    tb = self.tb

    XL.wait_rising(CLK)
    XL.wait_for(X.parse_time('1ns'))
    RST_N = 1

    for svalid, sdata, slast, mready in tb.cycles:
      XL.wait_rising(CLK)
      XL.wait_for(X.parse_time('1ns'))
      S_VALID = svalid
      S_DATA = sdata
      S_LAST = slast
      M_READY = mready

    XL.wait_rising(CLK)
    XL.wait_for(X.parse_time('1ns'))

    # Cleanup: every frame started on the wire must have been explicitly
    # terminated exactly once, and no byte may be left undelivered.
    if midx != tb.nwire:
      XL.report('Wire byte count mismatch: midx={midx} (should be {nwire})',
                severity=XL.ERROR, midx=midx, nwire=tb.nwire)

    if sidx != tb.nin:
      XL.report('Input byte count mismatch: sidx={sidx} (should be {nin})',
                severity=XL.ERROR, sidx=sidx, nin=tb.nin)

    if mends != tb.nframes:
      XL.report('End-of-frame count mismatch: mends={mends} (should be {nframes})',
                severity=XL.ERROR, mends=mends, nframes=tb.nframes)

    XL.write('TB DONE: nframes={nframes} nwire={nwire} nin={nin} ncyc={ncyc}',
             nframes=tb.nframes, nwire=tb.nwire, nin=tb.nin, ncyc=tb.ncyc)
    XL.finish()

  @X.hdl_process(kind=X.INIT_PROCESS)
  def watchdog(self):
    tb = self.tb
    XL.wait_for(X.parse_time(f'{20 * tb.ncyc}ns'))
    XL.report('Watchdog timeout', severity=XL.ERROR)
    XL.finish()
