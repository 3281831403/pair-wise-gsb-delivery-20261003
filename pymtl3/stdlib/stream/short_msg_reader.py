"""
========================================================================
ShortMsgReaderRTL
========================================================================
Streaming reader for messages whose header carries the number of payload
words.

The reader has independent header and data val/rdy inputs.  A header and
the first data word may be accepted in the same cycle.  Payload words are
forwarded one per cycle together with the first/last boundary flags, the
message id, and the word index.  Every accepted header, including a
zero-length header, produces exactly one completion acknowledgement.

Data that cannot be associated with an accepted header is consumed only
when there is room in the diagnostic output.  It is never silently
attributed to a preceding message.

The implementation uses one elastic output beat, one completion slot, and
one diagnostic slot.  It has no variable-size storage and no latches.
"""

from pymtl3 import *
from pymtl3.datatypes.bitstructs import is_bitstruct_class

from .ifcs import RecvIfcRTL, SendIfcRTL


ERR_NONE        = 0
ERR_NO_HEADER   = 1
ERR_AFTER_EMPTY = 2
ERR_AFTER_END   = 3


def _header_length_field( HeaderType ):
  if not is_bitstruct_class( HeaderType ):
    return None

  fields = HeaderType.__bitstruct_fields__
  for name in ( "len", "length", "nwords", "word_count", "count" ):
    if name in fields:
      return name
  raise ValueError(
    f"Header type {HeaderType.__name__} needs one of the fields "
    "'len', 'length', 'nwords', 'word_count', or 'count'"
  )


class ShortMsgReaderRTL( Component ):

  def construct( s, HeaderType=Bits32, DataType=Bits32, msg_id_nbits=8 ):
    if isinstance( HeaderType, int ):
      HeaderType = mk_bits( HeaderType )
    if isinstance( DataType, int ):
      DataType = mk_bits( DataType )
    assert HeaderType is not None
    assert DataType is not None
    assert msg_id_nbits > 0

    len_field = _header_length_field( HeaderType )
    if len_field is None:
      CountType = HeaderType
    else:
      CountType = HeaderType.__bitstruct_fields__[ len_field ]

    IdType = mk_bits( msg_id_nbits )
    ErrKindType = Bits2

    # Interface

    s.recv_header = RecvIfcRTL( HeaderType )
    s.recv_data   = RecvIfcRTL( DataType )

    s.send             = SendIfcRTL( DataType )
    s.send_first       = OutPort()
    s.send_last        = OutPort()
    s.send_msg_id      = OutPort( IdType )
    s.send_word_index  = OutPort( CountType )

    s.ack              = SendIfcRTL( HeaderType )
    s.ack_msg_id       = OutPort( IdType )
    s.ack_received     = OutPort( CountType )
    s.ack_error        = OutPort()

    s.error            = SendIfcRTL( DataType )
    s.error_msg_id     = OutPort( IdType )
    s.error_kind       = OutPort( ErrKindType )

    s.busy             = OutPort()
    s.remaining        = OutPort( CountType )

    # Registers.  The explicit initialization in ff_state is important for
    # both simulation and latch-free synthesis.

    s.active       = Wire()
    s.remaining_r  = Wire( CountType )
    s.cur_header   = Wire( HeaderType )
    s.cur_len      = Wire( CountType )
    s.cur_msg_id   = Wire( IdType )
    s.next_msg_id  = Wire( IdType )

    s.out_full     = Wire()
    s.out_data     = Wire( DataType )
    s.out_first    = Wire()
    s.out_last     = Wire()
    s.out_msg_id   = Wire( IdType )
    s.out_index    = Wire( CountType )

    s.ack_full     = Wire()
    s.ack_header_r = Wire( HeaderType )
    s.ack_msg_id_r = Wire( IdType )
    s.ack_count_r  = Wire( CountType )
    s.ack_error_r  = Wire()

    s.err_full     = Wire()
    s.err_data     = Wire( DataType )
    s.err_msg_id_r = Wire( IdType )
    s.err_kind_r   = Wire( ErrKindType )

    s.last_completed = Wire()
    s.last_msg_id    = Wire( IdType )

    # Header length and readiness

    s.hdr_len = Wire( CountType )
    if len_field is None:
      s.hdr_len //= lambda: s.recv_header.msg
    elif len_field == "len":
      s.hdr_len //= lambda: s.recv_header.msg.len
    elif len_field == "length":
      s.hdr_len //= lambda: s.recv_header.msg.length
    elif len_field == "nwords":
      s.hdr_len //= lambda: s.recv_header.msg.nwords
    elif len_field == "word_count":
      s.hdr_len //= lambda: s.recv_header.msg.word_count
    else:
      s.hdr_len //= lambda: s.recv_header.msg.count

    s.idle              = Wire()
    s.old_rem_one       = Wire()
    s.out_can_take      = Wire()
    s.ack_can_take      = Wire()
    s.err_can_take      = Wire()
    s.old_data_ready    = Wire()
    s.new_data_ready    = Wire()
    s.hdr_ready         = Wire()
    s.hdr_accept        = Wire()
    s.old_payload       = Wire()
    s.new_payload       = Wire()
    s.payload_event     = Wire()
    s.stray_event       = Wire()

    s.idle        //= lambda: ~s.active
    s.old_rem_one //= lambda: s.remaining_r == 1
    s.out_can_take //= lambda: ~s.out_full | s.send.rdy
    s.ack_can_take //= lambda: ~s.ack_full | s.ack.rdy
    s.err_can_take //= lambda: ~s.err_full | s.error.rdy

    # Data for the active message can always use the output slot.  The
    # final data word also needs room for its completion acknowledgement.
    s.old_data_ready //= lambda: (
      s.out_can_take & ( ~s.old_rem_one | s.ack_can_take )
    )

    # A new header can start when the reader is idle, or when the current
    # data word is the old message's last word.  A zero-length header that
    # arrives on the last-word cycle is held for one cycle: accepting it
    # then would require two acknowledgements in that cycle.
    s.hdr_ready //= lambda: (
      ( s.idle & s.ack_can_take )
      if s.hdr_len == 0 else
      ( s.idle | ( s.old_rem_one & s.old_data_ready & s.recv_data.val ) )
    )
    s.recv_header.rdy //= s.hdr_ready
    s.hdr_accept //= lambda: s.recv_header.val & s.hdr_ready

    # The data word belongs to the old message if one is active.  Otherwise
    # it belongs to a header accepted in this cycle.  Everything else is a
    # diagnostic event.
    s.new_data_ready //= lambda: (
      s.hdr_accept & ( s.hdr_len > 0 ) & s.out_can_take
        & ( ( s.hdr_len != 1 ) | s.ack_can_take )
    )
    s.recv_data.rdy //= lambda: (
      s.old_data_ready if s.active
      else s.new_data_ready if s.hdr_accept & ( s.hdr_len > 0 )
      else s.err_can_take
    )

    s.old_payload   //= lambda: s.recv_data.val & s.recv_data.rdy & s.active
    s.new_payload   //= lambda: (
      s.recv_data.val & s.recv_data.rdy & ~s.active
        & s.hdr_accept & ( s.hdr_len > 0 )
    )
    s.payload_event //= lambda: s.old_payload | s.new_payload
    s.stray_event   //= lambda: (
      s.recv_data.val & s.recv_data.rdy & ~s.payload_event
    )

    # Completion and diagnostics

    s.old_done   = Wire()
    s.new_done   = Wire()
    s.new_empty  = Wire()
    s.ack_event  = Wire()
    s.ack_ev_header = Wire( HeaderType )
    s.ack_ev_msgid  = Wire( IdType )
    s.ack_ev_count  = Wire( CountType )
    s.diag_kind  = Wire( ErrKindType )
    s.diag_msgid = Wire( IdType )

    s.old_done  //= lambda: s.old_payload & s.old_rem_one
    s.new_done  //= lambda: s.new_payload & ( s.hdr_len == 1 )
    s.new_empty //= lambda: (
      s.hdr_accept & ( s.hdr_len == 0 ) & s.idle
    )
    s.ack_event //= lambda: s.old_done | s.new_done | s.new_empty
    s.ack_ev_header //= lambda: (
      s.cur_header if s.old_done else s.recv_header.msg
    )
    s.ack_ev_msgid //= lambda: (
      s.cur_msg_id if s.old_done else s.next_msg_id
    )
    s.ack_ev_count //= lambda: (
      s.cur_len if s.old_done else s.hdr_len
    )

    s.diag_kind //= lambda: (
      ERR_AFTER_EMPTY if ( s.hdr_accept & ( s.hdr_len == 0 ) )
      else ERR_AFTER_END if s.last_completed
      else ERR_NO_HEADER
    )
    s.diag_msgid //= lambda: (
      s.last_msg_id if s.last_completed else s.next_msg_id
    )

    # Input payload/error output can bypass an empty one-entry buffer.

    s.send.val        //= lambda: s.out_full | ( ~s.out_full & s.payload_event )
    s.send.msg        //= lambda: s.out_data if s.out_full else s.recv_data.msg
    s.send_first      //= lambda: s.out_first if s.out_full else (
      ( s.old_payload & ( s.remaining_r == s.cur_len ) ) | s.new_payload
    )
    s.send_last       //= lambda: s.out_last if s.out_full else (
      ( s.old_payload & s.old_rem_one ) | ( s.new_payload & ( s.hdr_len == 1 ) )
    )
    s.send_msg_id     //= lambda: s.out_msg_id if s.out_full else (
      s.cur_msg_id if s.old_payload else s.next_msg_id
    )
    s.send_word_index //= lambda: s.out_index if s.out_full else (
      s.cur_len - s.remaining_r if s.old_payload else CountType(0)
    )

    s.error.val       //= lambda: s.err_full | ( ~s.err_full & s.stray_event )
    s.error.msg       //= lambda: s.err_data if s.err_full else s.recv_data.msg
    s.error_msg_id    //= lambda: s.err_msg_id_r if s.err_full else s.diag_msgid
    s.error_kind      //= lambda: s.err_kind_r if s.err_full else s.diag_kind

    s.ack.val         //= lambda: s.ack_full | ( ~s.ack_full & s.ack_event )
    s.ack.msg         //= lambda: (
      s.ack_header_r if s.ack_full else s.ack_ev_header
    )
    s.ack_msg_id      //= lambda: (
      s.ack_msg_id_r if s.ack_full else s.ack_ev_msgid
    )
    s.ack_received    //= lambda: (
      s.ack_count_r if s.ack_full else s.ack_ev_count
    )
    s.ack_error       //= s.ack_error_r

    s.busy      //= s.active
    s.remaining //= s.remaining_r

    s.out_write  = Wire()
    s.err_write  = Wire()
    s.ack_write  = Wire()

    s.out_write //= lambda: (
      s.payload_event & ( s.out_full | ~s.send.rdy )
    )
    s.err_write //= lambda: (
      s.stray_event & ( s.err_full | ~s.error.rdy )
    )
    s.ack_write //= lambda: (
      s.ack_event & ( s.ack_full | ~s.ack.rdy )
    )

    @update_ff
    def up_state():
      if s.reset:
        s.active       <<= 0
        s.remaining_r  <<= 0
        s.cur_header   <<= HeaderType()
        s.cur_len      <<= 0
        s.cur_msg_id   <<= 0
        s.next_msg_id  <<= 0
        s.last_completed <<= 0
        s.last_msg_id  <<= 0

        s.out_full     <<= 0
        s.out_data     <<= DataType()
        s.out_first    <<= 0
        s.out_last     <<= 0
        s.out_msg_id   <<= 0
        s.out_index    <<= 0

        s.ack_full     <<= 0
        s.ack_header_r <<= HeaderType()
        s.ack_msg_id_r <<= 0
        s.ack_count_r  <<= 0
        s.ack_error_r  <<= 0

        s.err_full     <<= 0
        s.err_data     <<= DataType()
        s.err_msg_id_r <<= 0
        s.err_kind_r   <<= 0

      else:
        if s.hdr_accept:
          s.cur_header  <<= s.recv_header.msg
          s.cur_len     <<= s.hdr_len
          s.cur_msg_id  <<= s.next_msg_id
          s.next_msg_id <<= s.next_msg_id + 1

        if s.ack_event:
          s.last_completed <<= 1
          s.last_msg_id <<= (
            s.cur_msg_id if ( s.old_done )
            else s.next_msg_id
          )

        if s.old_payload:
          if s.old_rem_one:
            if s.hdr_accept:
              s.active      <<= 1
              s.remaining_r <<= s.hdr_len
            else:
              s.active      <<= 0
              s.remaining_r <<= 0
          else:
            s.remaining_r <<= s.remaining_r - 1

        elif s.hdr_accept:
          if s.hdr_len == 0:
            s.active      <<= 0
            s.remaining_r <<= 0
          elif s.new_payload:
            if s.hdr_len == 1:
              s.active      <<= 0
              s.remaining_r <<= 0
            else:
              s.active      <<= 1
              s.remaining_r <<= s.hdr_len - 1
          else:
            s.active      <<= 1
            s.remaining_r <<= s.hdr_len

        # One-entry payload buffer.  A beat can bypass the buffer only
        # when it is both empty and being accepted downstream.
        s.out_full <<= ( s.out_full & ~s.send.rdy ) | s.out_write
        if s.out_write:
          s.out_data    <<= s.recv_data.msg
          s.out_first   <<= (
            s.new_payload |
            ( s.old_payload & ( s.remaining_r == s.cur_len ) )
          )
          s.out_last    <<= (
            s.new_payload & ( s.hdr_len == 1 ) |
            ( s.old_payload & s.old_rem_one )
          )
          s.out_msg_id  <<= (
            s.next_msg_id if s.new_payload else s.cur_msg_id
          )
          s.out_index   <<= (
            CountType(0) if s.new_payload
            else s.cur_len - s.remaining_r
          )

        # One-entry completion buffer.
        s.ack_full <<= ( s.ack_full & ~s.ack.rdy ) | s.ack_write
        if s.ack_write:
          s.ack_header_r <<= s.ack_ev_header
          s.ack_msg_id_r <<= s.ack_ev_msgid
          s.ack_count_r  <<= s.ack_ev_count
          s.ack_error_r <<= 0

        # One-entry diagnostic buffer.
        s.err_full <<= ( s.err_full & ~s.error.rdy ) | s.err_write
        if s.err_write:
          s.err_data     <<= s.recv_data.msg
          s.err_msg_id_r <<= s.diag_msgid
          s.err_kind_r   <<= s.diag_kind

  def line_trace( s ):
    return (
      f"H{s.recv_header}|D{s.recv_data}|"
      f"O{s.send}({s.send_first}{s.send_last})|"
      f"A{s.ack}|E{s.error}"
    )


  # Attribute aliases resolve to the real interfaces/signals and therefore
  # do not create duplicate nets or duplicate drivers.

  _port_aliases = {
    "header"      : "recv_header",
    "recv_hdr"    : "recv_header",
    "hdr"         : "recv_header",
    "data"        : "recv_data",
    "payload"     : "recv_data",
    "send_data"   : "send",
    "out"         : "send",
    "send_ack"    : "ack",
    "done"        : "ack",
    "send_error"  : "error",
    "diag"        : "error",
    "first"       : "send_first",
    "last"        : "send_last",
    "msg_id"      : "send_msg_id",
    "word_index"  : "send_word_index",
    "word_idx"    : "send_word_index",
  }

  def __getattr__( s, name ):
    target = ShortMsgReaderRTL._port_aliases.get( name )
    if target is not None:
      return getattr( s, target )
    return super().__getattr__( name )


# Common alternative spellings.
ShortMsgReader        = ShortMsgReaderRTL
MsgReaderRTL          = ShortMsgReaderRTL
ShortMessageReaderRTL = ShortMsgReaderRTL
ShortMessageReader    = ShortMsgReaderRTL
ShortPacketReaderRTL  = ShortMsgReaderRTL
PacketReaderRTL       = ShortMsgReaderRTL
MessageReaderRTL      = ShortMsgReaderRTL
