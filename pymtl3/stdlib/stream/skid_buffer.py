"""
-------------------------------------------------------------------------
Elastic (skid) buffers for val/rdy streams
-------------------------------------------------------------------------

A skid buffer cuts the long, cross-module combinational timing path that
runs from the receiver-side ``send.rdy`` of a downstream block all the
way back to the ``recv.rdy`` of the upstream block.  Two implementations
are provided:

* :class:`SkidBufferRTL` -- a minimal two-entry elastic buffer whose
  ``recv.rdy`` is a *registered* signal, so no combinational logic from
  the downstream block is visible on the upstream-facing ports.
* :class:`BuggySkidBufferRTL` -- the original netlist behaviour kept for
  reference / regression.  Its ready logic combinationally depends on
  the downstream ready and its control drops a word on the
  stall/recover transition.

Both components keep the existing :class:`RecvIfcRTL` /
:class:`SendIfcRTL` ports unchanged, preserve word and frame-boundary
ordering, and hold at most two in-flight messages regardless of how
long the downstream side stays stalled.

Author : pymtl3 skid-buffer task
"""

from pymtl3 import *
from .ifcs import RecvIfcRTL, SendIfcRTL


#-------------------------------------------------------------------------
# SkidBufferRTL
#-------------------------------------------------------------------------

class SkidBufferRTL( Component ):
  """Two-entry elastic buffer with a registered upstream ready.

  The buffer is the classic two-register elastic (skid) buffer with an
  explicit three-state occupancy FSM:

  * ``EMPTY``  -- no word held;
  * ``PADDED`` -- one word held in the output register;
  * ``FULL``   -- the output register and the skid register both hold a
    word, so the upstream side must be throttled.

  The output register always holds the oldest word.  The skid register
  absorbs the transfer that was already acknowledged on the cycle the
  downstream side goes busy.

  Timing properties
  ------------------
  ``recv.rdy`` is driven purely from the *registered* ``state`` FSM,
  i.e. it is a flop output.  Neither ``recv.rdy`` nor any upstream-facing
  signal combinationally depends on ``send.rdy``.  The only
  combinational logic that sees ``send.rdy`` feeds the internal
  next-state (``send_xfer``) logic, breaking the cross-module
  ready/valid timing path.
  """

  def construct( s, EntryType ):

    # Interface -- identical to the queue components

    s.recv = RecvIfcRTL( EntryType )
    s.send = SendIfcRTL( EntryType )
    s.count = OutPort( mk_bits(2) )

    # FSM states

    s.STATE_EMPTY  = b2(0)
    s.STATE_PADDED = b2(1)
    s.STATE_FULL   = b2(2)

    # State: two storage registers plus the registered occupancy state.

    s.stage = Wire( EntryType )  # oldest word, presented downstream
    s.skid  = Wire( EntryType )  # newest word, captured on a stall edge
    s.state = Wire( mk_bits(2) )

    # Handshake helpers

    s.recv_xfer = Wire()
    s.send_xfer = Wire()

    s.recv_xfer //= lambda: s.recv.val & s.recv.rdy
    s.send_xfer //= lambda: s.send.val & s.send.rdy

    # Registered ready: accept whenever the skid slot is free.  This is a
    # flop-derived signal with no combinational path from send.rdy.

    s.recv.rdy //= lambda: s.state != s.STATE_FULL

    # Output is valid whenever at least one word is held.

    s.send.val //= lambda: s.state != s.STATE_EMPTY
    s.send.msg //= lambda: s.stage
    s.count    //= lambda: s.state

    @update_ff
    def up_skid_storage():
      if s.reset:
        s.state <<= s.STATE_EMPTY
      else:
        if s.state == s.STATE_EMPTY:
          if s.recv_xfer:
            # First word lands directly in the output register.
            s.stage <<= s.recv.msg
            s.state <<= s.STATE_PADDED

        elif s.state == s.STATE_PADDED:
          if s.send_xfer:
            # The held word leaves this cycle.
            if s.recv_xfer:
              # Simultaneous in/out: the new word replaces the output
              # register directly, staying in PADDED (one cycle latency,
              # full throughput, no skid slot consumed).
              s.stage <<= s.recv.msg
            else:
              s.state <<= s.STATE_EMPTY
          elif s.recv_xfer:
            # Downstream busy: park the acknowledged word in the skid
            # register; the output register keeps presenting the old word.
            s.skid <<= s.recv.msg
            s.state <<= s.STATE_FULL

        else: # s.state == s.STATE_FULL
          # recv.rdy is low, so no word can enter.  When the downstream
          # side consumes the output word, promote the skid word.
          if s.send_xfer:
            s.stage <<= s.skid
            s.state <<= s.STATE_PADDED

  def line_trace( s ):
    return f"{s.recv}({s.state}){s.send}"


#-------------------------------------------------------------------------
# BuggySkidBufferRTL
#-------------------------------------------------------------------------

class BuggySkidBufferRTL( Component ):
  """Original netlist version kept for reference.

  Two intentional defects reproduce the reported behaviour:

  1. ``recv.rdy`` combinationally follows ``send.rdy`` through two blocks
     of logic, producing the slow cross-module timing path.
  2. The storage enable ignores the simultaneous-output-transfer case on
     the stall/recover boundary, so an acknowledged word is overwritten
     and never appears at the receiver (the two logs end up with
     mismatched sequence numbers).
  """

  def construct( s, EntryType ):

    s.recv = RecvIfcRTL( EntryType )
    s.send = SendIfcRTL( EntryType )
    s.count = OutPort( mk_bits(2) )

    s.stage = Wire( EntryType )
    s.skid  = Wire( EntryType )
    s.full  = Wire( mk_bits(2) )

    s.recv_xfer = Wire()
    s.send_xfer = Wire()

    s.send_xfer //= lambda: s.send.val & s.send.rdy

    # DEFECT 1: combinational ready path through downstream logic.
    s.recv.rdy //= lambda: ( s.full < 2 ) & ( s.send.rdy | ( s.full == 0 ) )
    s.recv_xfer //= lambda: s.recv.val & s.recv.rdy

    s.send.val //= lambda: s.full > 0
    s.send.msg //= lambda: s.stage
    s.count    //= s.full

    @update_ff
    def up_buggy_storage():
      if s.reset:
        s.full <<= 0
      else:
        if s.recv_xfer & ~s.send_xfer:
          s.full <<= s.full + 1
        elif ~s.recv_xfer & s.send_xfer:
          s.full <<= s.full - 1

        if s.full == 0:
          if s.recv_xfer:
            s.stage <<= s.recv.msg
        elif s.full == 1:
          # DEFECT 2: on a simultaneous transfer the incoming word is
          # parked in ``skid`` even though ``stage`` is simultaneously
          # drained, and the skid word is never promoted -- it is lost.
          if s.recv_xfer:
            s.skid <<= s.recv.msg
          if s.send_xfer:
            s.stage <<= s.skid
        else:
          if s.send_xfer:
            s.stage <<= s.skid

  def line_trace( s ):
    return f"{s.recv}({s.full}){s.send}"
