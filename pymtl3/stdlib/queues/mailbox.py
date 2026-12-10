"""
========================================================================
mailbox.py
========================================================================
Fixed-capacity mailbox with ordinary writes and atomic get-and-replace.

The ``get`` interface returns the oldest value in the mailbox and, on the
same successful transaction, appends ``get.msg`` as its replacement.  A
stalled ``get`` leaves both ``get.ret`` and the mailbox contents unchanged.
"""

from collections import deque

from pymtl3 import *
from pymtl3.stdlib.ifcs import (
    GetPutIfcRTL,
    GetSwapIfcRTL,
    MailboxGetIfcRTL,
    PutGetIfcRTL,
)

from .enq_deq_ifcs import DeqIfcRTL, EnqIfcRTL


class MailboxRTL( Component ):

  def construct( s, EntryType, num_entries=2, capacity=None, depth=None ):

    if capacity is not None:
      assert depth is None
      num_entries = capacity
    if depth is not None:
      num_entries = depth

    assert num_entries > 0

    s.num_entries = num_entries

    PtrType   = mk_bits( max( 1, clog2( num_entries ) ) )
    CountType = mk_bits( clog2( num_entries+1 ) )

    s.put   = EnqIfcRTL( EntryType )
    s.get   = PutGetIfcRTL( EntryType )
    s.count = OutPort( CountType )

    # Compatibility aliases for users who prefer queue terminology.
    s.enq = EnqIfcRTL( EntryType )
    s.deq = DeqIfcRTL( EntryType )

    s.entry = [ Wire( EntryType ) for _ in range( num_entries ) ]
    s.head  = Wire( PtrType )
    s.tail  = Wire( PtrType )
    s.count_reg = Wire( CountType )

    s.put_xfer  = Wire( Bits1 )
    s.get_xfer  = Wire( Bits1 )
    s.enq_xfer  = Wire( Bits1 )
    s.deq_xfer  = Wire( Bits1 )

    s.count //= lambda: s.count_reg

    @update
    def up_outputs():
      s.put.rdy @= ~s.reset & ( s.count_reg < CountType(num_entries) ) | \
                   ( ~s.reset & ( s.count_reg > CountType(0) ) & \
                     s.deq.en & ~s.get.en )
      s.enq.rdy @= s.put.rdy & ~s.put.en

      s.get.rdy @= ~s.reset & ( s.count_reg > CountType(0) )
      s.deq.rdy @= ~s.reset & ( s.count_reg > CountType(0) ) & ~s.get.en
      s.get.ret @= s.entry[s.head]
      s.deq.ret @= s.entry[s.head]

      s.put_xfer @= s.put.en & s.put.rdy
      s.get_xfer @= s.get.en & s.get.rdy
      s.enq_xfer @= s.enq.en & s.enq.rdy & ~s.put_xfer

      # A get-and-replace consumes one entry and appends one entry, so it
      # does not free capacity.  A plain deq does, which lets a normal put
      # proceed in the same cycle when the mailbox is full.
      s.deq_xfer @= s.deq.en & s.deq.rdy & ~s.get_xfer

    @update_ff
    def up_state():
      if s.reset:
        s.head   <<= PtrType(0)
        s.tail   <<= PtrType(0)
        s.count_reg <<= CountType(0)
        for i in range( num_entries ):
          s.entry[i] <<= EntryType()
      else:
        if s.put_xfer | s.enq_xfer:
          s.entry[s.tail] <<= s.put.msg if s.put_xfer else s.enq.msg
          s.tail <<= s.tail + PtrType(1) if s.tail < PtrType(num_entries-1) \
                    else PtrType(0)

        if s.get_xfer:
          replacement_slot = s.tail
          if s.put_xfer | s.enq_xfer:
            replacement_slot = s.tail + PtrType(1) \
                               if s.tail < PtrType(num_entries-1) else PtrType(0)
          s.entry[replacement_slot] <<= s.get.msg
          s.head <<= s.head + PtrType(1) if s.head < PtrType(num_entries-1) \
                    else PtrType(0)
          s.tail <<= s.tail + PtrType(1) if s.tail < PtrType(num_entries-1) \
                    else PtrType(0)

        if s.deq_xfer:
          s.head <<= s.head + PtrType(1) if s.head < PtrType(num_entries-1) \
                    else PtrType(0)

        if s.put_xfer | s.enq_xfer:
          if s.deq_xfer:
            s.count_reg <<= s.count_reg
          else:
            s.count_reg <<= s.count_reg + CountType(1)
        elif s.deq_xfer:
          s.count_reg <<= s.count_reg - CountType(1)

  def line_trace( s ):
    return f"{s.put}({s.count}){s.get}"


class Mailbox1EntryRTL( MailboxRTL ):
  def construct( s, EntryType, num_entries=1 ):
    super().construct( EntryType, num_entries )


class Mailbox2EntryRTL( MailboxRTL ):
  def construct( s, EntryType, num_entries=2 ):
    super().construct( EntryType, num_entries )


class LocalMailboxRTL( MailboxRTL ):
  def construct( s, EntryType, num_entries=1 ):
    super().construct( EntryType, num_entries )


Mailbox1RTL        = Mailbox1EntryRTL
Mailbox2RTL        = Mailbox2EntryRTL
TwoEntryMailboxRTL = Mailbox2EntryRTL
Mailbox            = MailboxRTL
LocalMailbox       = LocalMailboxRTL


class MailboxCL( Component ):
  """Cycle-level mailbox with the same write/get-replace behavior."""

  def construct( s, num_entries=2 ):
    s.queue = deque( maxlen=num_entries )

  @non_blocking( lambda s: len( s.queue ) < s.queue.maxlen )
  def put( s, msg ):
    s.queue.append( msg )

  @non_blocking( lambda s: len( s.queue ) < s.queue.maxlen )
  def enq( s, msg ):
    s.queue.append( msg )

  @non_blocking( lambda s: len( s.queue ) > 0 )
  def get( s, replacement ):
    old = s.queue.popleft()
    s.queue.append( replacement )
    return old

  @non_blocking( lambda s: len( s.queue ) > 0 )
  def swap( s, replacement ):
    old = s.queue.popleft()
    s.queue.append( replacement )
    return old

  @non_blocking( lambda s: len( s.queue ) > 0 )
  def deq( s ):
    return s.queue.popleft()

  @non_blocking( lambda s: len( s.queue ) > 0 )
  def peek( s ):
    return s.queue[0]

  def line_trace( s ):
    return f"put(){len(s.queue)}get()"


LocalMailboxCL = MailboxCL
