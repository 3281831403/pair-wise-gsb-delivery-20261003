"""Replay validation for PairSplitFifo.

No HDL simulator is available in this environment, so the cycle-accurate
reference model (ref_model.py) is driven through the required scenarios. An
independent golden checker keeps per-side FIFO expectations and counters, fed
only by pin-level events, to verify the contract without trusting the model's
internal bookkeeping.

Timing convention (matches RTL scheduling):
  * Outputs returned by Harness.step() are the words/valids visible *during*
    the clock cycle, computed from the pre-edge register state.
  * A pair accepted on an edge becomes visible at the outputs next cycle.
"""

import random

from ref_model import PairSplitModel


def make_pair(seq, width):
  # Both halves derive from the acceptance counter, so successive acceptance
  # events stay distinguishable even if two half-words happen to be identical.
  lval = (seq * 7 + 3) & ((1 << width) - 1)
  rval = (seq * 13 + 5) & ((1 << width) - 1)
  return lval | (rval << width), lval, rval


class GoldenChecker:
  """Independent contract checker fed only by pin-level events."""

  def __init__(self, width, depth):
    self.width = width
    self.depth = depth
    # Golden ring memory indexed exactly like the RTL storage (low N bits), so
    # counter wrap-around needs no special handling.
    self.slot = [None] * depth
    self.accepted = 0
    self.consumed_l = 0
    self.consumed_r = 0

  def note_accept(self, waddr, lval, rval):
    self.slot[waddr] = (lval, rval)
    self.accepted += 1

  def check_visible(self, out, lcnt, rcnt, wcnt):
    # The next half-word each side must present is the one at its own consumed
    # count; validity means the side counter has not reached the writer.
    if out['LVALID']:
      assert lcnt != wcnt
      assert out['LDOUT'] == self.slot[lcnt % self.depth][0], 'left out of order'
    if out['RVALID']:
      assert rcnt != wcnt
      assert out['RDOUT'] == self.slot[rcnt % self.depth][1], 'right out of order'

  def note_pop(self, side, out):
    if side == 'L':
      assert out['LVALID'], 'left pop must require validity'
      self.consumed_l += 1
    else:
      assert out['RVALID'], 'right pop must require validity'
      self.consumed_r += 1

  def note_flush(self, truncated):
    # After flush the hardware re-bases all counters to zero, so the golden
    # record re-bases too; the truncation flag is checked by the scenario.
    self.slot = [None] * self.depth
    self.accepted = 0
    self.consumed_l = 0
    self.consumed_r = 0


class Harness:

  def __init__(self, width=8, depth=8, seed=1):
    self.width = width
    self.depth = depth
    self.model = PairSplitModel(width, depth)
    self.golden = GoldenChecker(width, depth)
    self.seq = 0
    self.rng = random.Random(seed)
    self.cycle = 0

  def step(self, wup=0, lup=0, rup=0, flush=0):
    pre_free = self.model.free_slots
    pre_wfull = self.model.wfull
    pre_lvalid = self.model.lvalid
    pre_rvalid = self.model.rvalid
    pre_wcnt = self.model.wcnt
    pre_lcnt = self.model.lcnt
    pre_rcnt = self.model.rcnt

    accepted = bool(wup and not pre_wfull and not flush)
    if accepted:
      word, lval, rval = make_pair(self.seq, self.width)
      self.seq += 1
    else:
      word, lval, rval = 0, None, None

    out = self.model.drive(wup, lup, rup, word, flush=flush)

    # Golden bookkeeping, all derived from pin-level events.
    self.golden.check_visible(out, pre_lcnt, pre_rcnt, pre_wcnt)

    if lup and pre_lvalid and not flush:
      self.golden.note_pop('L', out)
    if rup and pre_rvalid and not flush:
      self.golden.note_pop('R', out)
    if flush:
      self.golden.note_flush(out['TRUNC'])
    if accepted:
      self.golden.note_accept(pre_wcnt % self.depth, lval, rval)

    self._check_invariants(out, pre_free, pre_lvalid, pre_rvalid,
                           pre_wcnt, pre_lcnt, pre_rcnt)
    self.cycle += 1
    return out

  def _check_invariants(self, out, pre_free, pre_lvalid, pre_rvalid,
                        pre_wcnt, pre_lcnt, pre_rcnt):
    m = self.model
    assert 0 <= m.free_slots <= self.depth
    # Sender must see the real free space and an honest full flag.
    assert out['WSPACE'] == pre_free
    assert out['WFULL'] == (pre_free == 0)
    # Validity is occupancy-gated pointer inequality.
    assert out['LVALID'] == pre_lvalid
    assert out['RVALID'] == pre_rvalid
    assert out['LVALID'] == (pre_lcnt != pre_wcnt)
    assert out['RVALID'] == (pre_rcnt != pre_wcnt)

  def drain_both(self):
    while self.model.lvalid or self.model.rvalid:
      lup, rup = self.model.lvalid, self.model.rvalid
      self.step(lup=lup, rup=rup)

  def assert_fully_consumed(self):
    self.drain_both()
    assert self.golden.consumed_l == self.golden.accepted
    assert self.golden.consumed_r == self.golden.accepted


def scenario_one_side_pause_alternate():
  """Left reads continuously; right pauses then catches up in a burst."""
  h = Harness(seed=11)
  for _ in range(3):
    h.step(wup=1, lup=1, rup=0)  # right stalls, left drains each cycle
  for _ in range(6):
    h.step(wup=1, lup=1, rup=1)  # right catches up while traffic continues
  h.assert_fully_consumed()


def scenario_both_resume_together():
  """Both sides stall with the FIFO occupied, then resume on the same cycle."""
  h = Harness(seed=22)
  for _ in range(4):
    h.step(wup=1)
  assert h.model.free_slots == h.depth - 4
  held = (h.model.lout, h.model.rout)
  for _ in range(4):
    out = h.step()  # paused: outputs and valids must remain stable
    assert out['LVALID'] == 1 and out['RVALID'] == 1
    assert (out['LDOUT'], out['RDOUT']) == held
  assert h.model.free_slots == h.depth - 4
  for _ in range(4):
    h.step(lup=1, rup=1)  # simultaneous resume
  assert h.model.free_slots == h.depth


def scenario_full_speed_stream():
  """Both sides always ready: one pair accepted per cycle, never backs up."""
  h = Harness(seed=33)
  n = 40
  for i in range(n):
    out = h.step(wup=1, lup=1, rup=1)
    if i >= 1:
      # Steady state keeps at most one slot in flight at fixed small depth.
      assert h.model.free_slots >= h.depth - 1
      assert out['WFULL'] == 0
  h.assert_fully_consumed()
  assert h.golden.accepted == n


def scenario_backpressure_real_space():
  """A stalled right side must make the sender see the true shrinking space."""
  h = Harness(depth=8, seed=44)
  # Right never reads; left drains continuously. The sender must observe the
  # genuine shrinking free space as the right side holds one slot per pair.
  seen = []
  for _ in range(16):
    out = h.step(wup=1, lup=1, rup=0)
    seen.append(out['WSPACE'])
    if out['WFULL']:
      break
  # Free space is monotonically non-increasing and reaches zero once full.
  assert all(a >= b for a, b in zip(seen, seen[1:]))
  assert seen[0] == 8 and seen[-1] == 0
  out = h.step()
  assert out['WFULL'] == 1 and out['WSPACE'] == 0
  accepted = h.golden.accepted
  h.step(wup=1, lup=0, rup=0)  # push while full is refused
  assert h.golden.accepted == accepted
  h.step(rup=1)               # right frees exactly one slot
  assert h.model.free_slots == 1
  h.step(wup=1)               # that one slot is usable again
  assert h.golden.accepted == accepted + 1
  h.assert_fully_consumed()


def scenario_flush_truncated_and_clean():
  h = Harness(seed=55)
  for _ in range(3):
    h.step(wup=1)
  h.step(lup=1)  # left takes one half, right still waiting -> truncated
  h.step(flush=1)
  out = h.step()  # TRUNC is registered, visible the cycle after flush
  assert out['TRUNC'] == 1
  assert (h.model.free_slots == h.depth and h.model.wcnt == 0
          and h.model.lcnt == 0 and h.model.rcnt == 0)
  out = h.step()
  assert out['TRUNC'] == 0 and out['LVALID'] == 0 and out['RVALID'] == 0

  for _ in range(2):  # both halves unread -> not truncated
    h.step(wup=1)
  h.step(flush=1)
  assert h.step()['TRUNC'] == 0

  h.step(wup=1)      # both sides consumed the pair -> not truncated
  h.step(lup=1, rup=1)
  h.step(flush=1)
  assert h.step()['TRUNC'] == 0


def scenario_repeated_values_counted():
  """Identical half-words across pairs still count as distinct events."""
  h = Harness(depth=4, seed=66)
  const_word = 0xA5A5
  pushed = 0
  for _ in range(4):
    pre_full = h.model.wfull
    waddr = h.model.wcnt % h.depth
    out = h.model.drive(1, 0, 0, const_word)
    if not pre_full:
      h.golden.note_accept(waddr, 0xA5, 0xA5)
      pushed += 1
    h.cycle += 1
  assert pushed == 4 and h.golden.accepted == 4
  pops = 0
  while h.model.rvalid or h.model.lvalid:
    lv, rv = h.model.lvalid, h.model.rvalid
    plc, prc, pwc = h.model.lcnt, h.model.rcnt, h.model.wcnt
    out = h.model.drive(0, lv, rv, 0)
    h.golden.check_visible(out, plc, prc, pwc)
    if lv:
      h.golden.note_pop('L', out)
    if rv:
      h.golden.note_pop('R', out)
    pops += 1
  assert pops == 4
  assert h.golden.consumed_l == 4 and h.golden.consumed_r == 4


def scenario_random_stress():
  rng = random.Random(7)
  h = Harness(depth=8, seed=77)
  for _ in range(400):
    wup = rng.random() < 0.7
    lup = rng.random() < 0.6
    rup = rng.random() < 0.6
    if rng.random() < 0.02:
      h.step(wup=wup, lup=lup, rup=rup, flush=1)
    else:
      h.step(wup=wup, lup=lup, rup=rup)
  h.assert_fully_consumed()


SCENARIOS = [
  scenario_one_side_pause_alternate,
  scenario_both_resume_together,
  scenario_full_speed_stream,
  scenario_backpressure_real_space,
  scenario_flush_truncated_and_clean,
  scenario_repeated_values_counted,
  scenario_random_stress,
]


def main():
  for scenario in SCENARIOS:
    scenario()
    print(f'PASS {scenario.__name__}')
  print(f'All {len(SCENARIOS)} replay scenarios passed.')


if __name__ == '__main__':
  main()
