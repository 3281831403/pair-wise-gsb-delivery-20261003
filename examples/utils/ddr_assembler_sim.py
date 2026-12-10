"""Cycle-accurate reference model and randomized checks for DdrAssembler.

The repository HDL backends (GHDL/Verilator) are not available in every
environment. This script models the exact register semantics generated from
ddr_assembler.py at half-clock resolution and exercises every contract from
the specification directly in Python:

  * one assembled word per input period at fixed order, continuous flow;
  * a configuration change between the two edges keeps the running word on its
    original (frozen) configuration, which is delivered together with it;
  * a reset after the first half invalidates the partial capture, so a stale
    half is never merged with a half from the new configuration;
  * equal halves still produce a valid word (validity never relies on the data);
  * a randomly pausing reader never loses a fully collected word, within the
    finite acceptance bound exposed through READY.
"""

import random


class DdrAssemblerModel:

  def __init__(self, half_width=8):
    self.half_width = half_width
    self.half_mask = (1 << half_width) - 1
    self.reset()

  def reset(self):
    # Rising-edge domain.
    self.half_lo = 0
    self.start_conn = 0
    self.capture_pending = 0
    # Falling-edge domain.
    self.hi_lo = 0
    self.half_hi = 0
    self.hi_conn = 0
    self.word_ready = 0
    # Skid buffer (rising-edge domain).
    self.head_valid = 0
    self.head_data = 0
    self.head_conn = 0
    self.skid_valid = 0
    self.skid_data = 0
    self.skid_conn = 0

  @property
  def occupancy(self):
    return self.head_valid + self.skid_valid

  @property
  def ready(self):
    return 1 if ((self.capture_pending | self.word_ready) == 0
                 and self.occupancy <= 1) else 0

  @property
  def outputs(self):
    return dict(READY=self.ready,
                WDATA=self.head_data,
                WCONN=self.head_conn,
                TVALID=self.head_valid)

  def rising_edge(self, rst_n, dh, conn, dv, rden):
    ready = self.ready
    push = self.word_ready
    pop = self.head_valid & (1 if rden else 0)

    if not rst_n:
      self.head_valid = 0
      self.head_conn = 0
      self.skid_valid = 0
      self.skid_conn = 0
      self.word_ready = 0

      self.capture_pending = 0
      self.start_conn = 0
      self.half_lo = 0
    else:
      if pop:
        self.head_valid = self.skid_valid
        self.head_data = self.skid_data
        self.head_conn = self.skid_conn
        self.skid_valid = 0

      if push:
        word = ((self.half_hi << self.half_width) | self.hi_lo)
        if self.head_valid == 0:
          self.head_valid = 1
          self.head_data = word
          self.head_conn = self.hi_conn
        elif pop:
          self.head_valid = 1
          self.head_data = word
          self.head_conn = self.hi_conn
        else:
          # READY reserves a slot: a push with the head occupied and no pop can
          # only land in an empty skid entry, never overflow.
          assert self.skid_valid == 0, 'skid overflow: no free entry on push'
          self.skid_valid = 1
          self.skid_data = word
          self.skid_conn = self.hi_conn
        self.word_ready = 0

      if ready and dv:
        self.half_lo = dh & self.half_mask
        self.start_conn = conn
        self.capture_pending = 1
      else:
        self.capture_pending = 0

  def falling_edge(self, rst_n, dl):
    if not rst_n:
      self.hi_lo = 0
      self.half_hi = 0
      self.hi_conn = 0
      self.word_ready = 0
    elif self.capture_pending:
      self.hi_lo = self.half_lo
      self.half_hi = dl & self.half_mask
      self.hi_conn = self.start_conn
      self.word_ready = 1


def _wait_ready(model, rst_n=1):
  guard = 0
  while model.ready != 1:
    model.rising_edge(rst_n, 0, 0, 0, 0)
    model.falling_edge(rst_n, 0)
    guard += 1
    assert guard < 100, 'READY never recovered'


def _capture_window(model, lo, hi, conn, conn_at_fall=None):
  _wait_ready(model)
  model.rising_edge(1, lo, conn, 1, 0)
  model.falling_edge(1, hi)
  if conn_at_fall is not None:
    # The link changes configuration only after the falling edge samples DL;
    # record that the frozen configuration must remain the rising-edge one.
    assert model.hi_conn == conn
    assert conn_at_fall != conn


def _drain(model, expected, conn):
  guard = 0
  while model.outputs['TVALID'] != 1:
    model.rising_edge(1, 0, 0, 0, 0)
    model.falling_edge(1, 0)
    guard += 1
    assert guard < 100, 'word never became valid'
  out = model.outputs
  assert out['WDATA'] == expected, f'data {out["WDATA"]} != {expected}'
  assert out['WCONN'] == conn, f'conn {out["WCONN"]} != {conn}'
  model.rising_edge(1, 0, 0, 0, 1)
  model.falling_edge(1, 0)


def run_continuous(rng, half_width, num_words, stall_prob):
  """Fixed-order continuous flow; the reader may pause randomly."""
  model = DdrAssemblerModel(half_width=half_width)
  mask = model.half_mask
  sent, emitted = [], []

  model.rising_edge(0, 0, 0, 0, 0)
  model.falling_edge(0, 0)

  idx = 0
  guard = 0
  while len(sent) < num_words:
    guard += 1
    assert guard < num_words * 100, 'continuous feed made no progress'

    out = model.outputs
    rden = 1 if (out['TVALID'] and rng.random() >= stall_prob) else 0
    if rden:
      emitted.append((out['WDATA'], out['WCONN']))

    if not model.ready:
      model.rising_edge(1, 0, 0, 0, rden)
      model.falling_edge(1, 0)
      continue

    lo = rng.randint(0, mask)
    hi = lo if idx % 7 == 0 else rng.randint(0, mask)
    conn = idx & 1
    sent.append(((hi << half_width) | lo, conn))
    idx += 1

    model.rising_edge(1, lo, conn, 1, rden)
    model.falling_edge(1, hi)

  # Drain the rest while asserting the finite bound.
  drain_guard = 0
  while len(emitted) < num_words:
    assert model.occupancy <= 2, f'unbounded occupancy {model.occupancy}'
    out = model.outputs
    if out['TVALID']:
      emitted.append((out['WDATA'], out['WCONN']))
      model.rising_edge(1, 0, 0, 0, 1)
    else:
      model.rising_edge(1, 0, 0, 0, 0)
    model.falling_edge(1, 0)
    drain_guard += 1
    assert drain_guard < num_words * 100, 'drain made no progress'

  assert emitted == sent, 'continuous flow reordered or corrupted words'


def run_between_edge_swap(rng, half_width, num_words):
  """CONN changes between the two edges; each word keeps its old CONN."""
  model = DdrAssemblerModel(half_width=half_width)
  mask = model.half_mask

  model.rising_edge(0, 0, 0, 0, 0)
  model.falling_edge(0, 0)

  for idx in range(num_words):
    lo = rng.randint(0, mask)
    hi = rng.randint(0, mask)
    conn = idx & 1
    word = (hi << half_width) | lo

    # The previous word was popped, leaving the buffer empty and READY high.
    assert model.ready == 1
    # Rising edge accepts the first half and freezes the configuration.
    model.rising_edge(1, lo, conn, 1, 0)
    # The link reorders between the edges; DL still belongs to this window.
    model.falling_edge(1, hi)
    assert model.hi_conn == conn
    # Next rising edge enqueues the frozen complete word into the head.
    model.rising_edge(1, 0, 1 - conn, 0, 0)
    model.falling_edge(1, 0)
    # Read the head, freeing it before the next capture window opens.
    assert model.outputs['TVALID'] == 1
    assert model.outputs['WDATA'] == word
    assert model.outputs['WCONN'] == conn
    model.rising_edge(1, 0, 1 - conn, 0, 1)
    model.falling_edge(1, 0)


def run_reset_mid_window(rng, half_width):
  """Reset after the first half discards the partial capture, never mixes."""
  model = DdrAssemblerModel(half_width=half_width)
  mask = model.half_mask

  model.rising_edge(0, 0, 0, 0, 0)
  model.falling_edge(0, 0)

  old_lo = rng.randint(1, mask)
  model.rising_edge(1, old_lo, 1, 1, 0)
  assert model.capture_pending == 1

  # Reset arrives after the first half was captured, before the falling edge
  # would complete the word. Both edge domains must discard the partial work.
  model.rising_edge(0, old_lo, 1, 0, 0)
  model.falling_edge(0, rng.randint(0, mask))
  assert model.capture_pending == 0 and model.word_ready == 0
  assert model.occupancy == 0, 'reset left a buffered word'

  new_lo = rng.randint(0, mask)
  new_hi = rng.randint(0, mask)
  expected = (new_hi << half_width) | new_lo

  model.rising_edge(1, new_lo, 0, 1, 0)
  model.falling_edge(1, new_hi)
  model.rising_edge(1, 0, 0, 0, 0)
  model.falling_edge(1, 0)

  out = model.outputs
  assert out['TVALID'] == 1, 'valid word missing after clean recapture'
  assert out['WDATA'] == expected, 'stale half merged after reset'
  assert out['WCONN'] == 0, 'stale configuration survived reset'


def run_backpressure_bound(rng, half_width, num_words):
  """Reader holds off: acceptance is finite and no accepted word is lost."""
  model = DdrAssemblerModel(half_width=half_width)
  mask = model.half_mask
  accepted = []

  model.rising_edge(0, 0, 0, 0, 0)
  model.falling_edge(0, 0)

  idx = 0
  while idx < num_words:
    if model.ready:
      lo, hi = rng.randint(0, mask), rng.randint(0, mask)
      conn = idx & 1
      accepted.append(((hi << half_width) | lo, conn))
      model.rising_edge(1, lo, conn, 1, 0)
      model.falling_edge(1, hi)
      idx += 1
    else:
      before = model.occupancy + model.word_ready
      # DV stays low: an idle link must not change the in-flight state.
      model.rising_edge(1, rng.randint(0, mask), 1, 0, 0)
      model.falling_edge(1, rng.randint(0, mask))
      after = model.occupancy + model.word_ready
      assert after == before, 'a non-accepted input changed in-flight state'
      assert model.occupancy <= 2, 'acceptance exceeded the finite bound'
      break

  assert model.occupancy <= 2, 'acceptance exceeded the finite bound'

  drained = []
  guard = 0
  while len(drained) < len(accepted):
    assert model.occupancy <= 2
    out = model.outputs
    if out['TVALID']:
      drained.append((out['WDATA'], out['WCONN']))
      model.rising_edge(1, 0, 0, 0, 1)
    else:
      model.rising_edge(1, 0, 0, 0, 0)
    model.falling_edge(1, 0)
    guard += 1
    assert guard < len(accepted) * 100 + 50, 'drain made no progress'

  assert drained == accepted, 'backpressure dropped or reordered a word'


def main():
  rng = random.Random(20261210)
  for half_width in (1, 4, 8, 16):
    for stall_prob in (0.0, 0.3, 0.8):
      run_continuous(rng, half_width, 300, stall_prob)
    run_between_edge_swap(rng, half_width, 100)
    run_reset_mid_window(rng, half_width)
    run_backpressure_bound(rng, half_width, 50)
  print('ddr_assembler reference checks: OK')


if __name__ == '__main__':
  main()
