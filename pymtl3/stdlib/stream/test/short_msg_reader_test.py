"""Cycle-level tests for the streaming short-message reader."""

from pymtl3 import *
from pymtl3.passes.PassGroups import DefaultPassGroup

from ..short_msg_reader import (
  ERR_AFTER_EMPTY,
  ERR_AFTER_END,
  ERR_NO_HEADER,
  ShortMsgReaderRTL,
)


HeaderType = Bits8
DataType   = Bits32


class ReaderTB( Component ):

  def construct( s, Header=HeaderType, Data=DataType ):
    s.dut = ShortMsgReaderRTL( Header, Data )


def make_tb():
  tb = ReaderTB()
  tb.elaborate()
  tb.apply( DefaultPassGroup( linetrace=False ) )
  tb.sim_reset()

  tb.dut.recv_header.val @= 0
  tb.dut.recv_header.msg @= 0
  tb.dut.recv_data.val @= 0
  tb.dut.recv_data.msg @= 0
  tb.dut.send.rdy @= 1
  tb.dut.ack.rdy @= 1
  tb.dut.error.rdy @= 1
  tb.sim_eval_combinational()
  return tb


def drive( tb, header_val=0, header=0, data_val=0, data=0,
           send_rdy=1, ack_rdy=1, error_rdy=1 ):
  tb.dut.recv_header.val @= header_val
  tb.dut.recv_header.msg @= header
  tb.dut.recv_data.val @= data_val
  tb.dut.recv_data.msg @= data
  tb.dut.send.rdy @= send_rdy
  tb.dut.ack.rdy @= ack_rdy
  tb.dut.error.rdy @= error_rdy
  tb.sim_eval_combinational()


def tick( tb ):
  tb.sim_tick()
  tb.sim_eval_combinational()


def beat( tb ):
  assert tb.dut.send.val
  return (
    int( tb.dut.send.msg ),
    int( tb.dut.send_first ),
    int( tb.dut.send_last ),
    int( tb.dut.send_msg_id ),
    int( tb.dut.send_word_index ),
  )


def ack( tb ):
  assert tb.dut.ack.val
  return (
    int( tb.dut.ack.msg ),
    int( tb.dut.ack_msg_id ),
    int( tb.dut.ack_received ),
    int( tb.dut.ack_error ),
  )


def diag( tb ):
  assert tb.dut.error.val
  return (
    int( tb.dut.error.msg ),
    int( tb.dut.error_msg_id ),
    int( tb.dut.error_kind ),
  )


def test_zero_length_header_has_its_own_ack():
  tb = make_tb()

  drive( tb, header_val=1, header=0 )
  assert tb.dut.recv_header.rdy
  assert ack( tb ) == ( 0, 0, 0, 0 )
  tick( tb )

  drive( tb )
  assert not tb.dut.send.val
  assert not tb.dut.error.val
  tick( tb )
  assert not tb.dut.ack.val


def test_header_and_first_word_in_same_cycle():
  tb = make_tb()

  drive( tb, header_val=1, header=2, data_val=1, data=0x11111111 )
  assert tb.dut.recv_header.rdy
  assert tb.dut.recv_data.rdy
  assert beat( tb ) == ( 0x11111111, 1, 0, 0, 0 )
  tick( tb )

  drive( tb, data_val=1, data=0x22222222 )
  assert beat( tb ) == ( 0x22222222, 0, 1, 0, 1 )
  assert ack( tb ) == ( 2, 0, 2, 0 )
  tick( tb )

  drive( tb )
  assert not tb.dut.ack.val


def test_header_starts_at_last_word_boundary():
  tb = make_tb()

  # Message 0 has two words.  Message 1's header arrives on word 0's
  # last-word cycle, so it must be accepted without consuming that word
  # twice.
  drive( tb, header_val=1, header=2, data_val=1, data=0xcafe0000 )
  assert beat( tb ) == ( 0xcafe0000, 1, 0, 0, 0 )
  assert not tb.dut.ack.val
  tick( tb )

  drive( tb, header_val=1, header=1, data_val=1, data=0xbeef0000 )
  assert tb.dut.recv_header.rdy
  assert beat( tb ) == ( 0xbeef0000, 0, 1, 0, 1 )
  assert ack( tb ) == ( 2, 0, 2, 0 )
  tick( tb )

  drive( tb, data_val=1, data=0x0badbabe )
  assert beat( tb ) == ( 0x0badbabe, 1, 1, 1, 0 )
  assert ack( tb ) == ( 1, 1, 1, 0 )
  tick( tb )

  drive( tb )
  assert not tb.dut.ack.val


def test_two_empty_messages_after_a_payload_message():
  tb = make_tb()

  drive( tb, header_val=1, header=1, data_val=1, data=0x12345678 )
  assert beat( tb ) == ( 0x12345678, 1, 1, 0, 0 )
  assert ack( tb ) == ( 1, 0, 1, 0 )
  tick( tb )

  drive( tb, header_val=1, header=0 )
  assert ack( tb ) == ( 0, 1, 0, 0 )
  tick( tb )
  assert tb.dut.recv_header.rdy

  drive( tb, header_val=1, header=0 )
  assert ack( tb ) == ( 0, 2, 0, 0 )
  tick( tb )

  drive( tb )
  assert not tb.dut.ack.val


def test_data_without_header_is_diagnosed():
  tb = make_tb()

  drive( tb, data_val=1, data=0xdeadbeef )
  assert tb.dut.recv_data.rdy
  assert diag( tb ) == ( 0xdeadbeef, 0, ERR_NO_HEADER )
  assert not tb.dut.send.val
  tick( tb )

  drive( tb )
  assert not tb.dut.error.val


def test_oversize_word_can_precede_immediate_new_header():
  tb = make_tb()

  drive( tb, header_val=1, header=1, data_val=1, data=0xaaaa0000 )
  tick( tb )

  # One word too many: it is not silently attached to the completed
  # message.  It is visible as a diagnostic event tagged with message 0.
  drive( tb, data_val=1, data=0xbbbb0000 )
  assert diag( tb ) == ( 0xbbbb0000, 0, ERR_AFTER_END )
  assert not tb.dut.send.val
  tick( tb )

  # The next legal header does not wait for a stale remaining count.
  drive( tb, header_val=1, header=1 )
  assert tb.dut.recv_header.rdy
  tick( tb )

  drive( tb, data_val=1, data=0xcccc0000 )
  assert beat( tb ) == ( 0xcccc0000, 1, 1, 1, 0 )
  tick( tb )


def test_word_with_new_header_is_attributed_to_that_header():
  tb = make_tb()

  drive( tb, header_val=1, header=1, data_val=1, data=0xaaaa0000 )
  assert ack( tb ) == ( 1, 0, 1, 0 )
  tick( tb )

  # This word is beyond message 0, but a new nonempty header is accepted
  # in the same cycle.  It therefore belongs to message 1 and is not a
  # stale word of message 0.
  drive( tb, header_val=1, header=1, data_val=1, data=0xbbbb0000 )
  assert tb.dut.recv_header.rdy
  assert not tb.dut.error.val
  assert beat( tb ) == ( 0xbbbb0000, 1, 1, 1, 0 )
  assert ack( tb ) == ( 1, 1, 1, 0 )
  tick( tb )

  drive( tb )
  assert not tb.dut.error.val


def test_stray_word_with_accepted_zero_header_is_diagnosed():
  tb = make_tb()

  drive( tb, header_val=1, header=0, data_val=1, data=0x0badf00d )
  assert tb.dut.recv_header.rdy
  assert tb.dut.recv_data.rdy
  assert ack( tb ) == ( 0, 0, 0, 0 )
  assert diag( tb ) == ( 0x0badf00d, 0, ERR_AFTER_EMPTY )
  tick( tb )

  drive( tb )
  assert not tb.dut.ack.val
  assert not tb.dut.send.val


def test_payload_and_boundary_are_stable_while_output_stalls():
  tb = make_tb()

  drive( tb, header_val=1, header=2, data_val=1, data=0x11111111,
         send_rdy=0 )
  tick( tb )

  drive( tb, send_rdy=0 )
  for _ in range( 3 ):
    assert beat( tb ) == ( 0x11111111, 1, 0, 0, 0 )
    assert not tb.dut.recv_data.rdy
    tb.sim_eval_combinational()

  # The stalled first word is sent while the second word goes to the
  # one-entry buffer.  Equal data values are still separate transactions.
  drive( tb, data_val=1, data=0x11111111, send_rdy=1 )
  assert beat( tb ) == ( 0x11111111, 1, 0, 0, 0 )
  assert tb.dut.recv_data.rdy
  assert ack( tb ) == ( 2, 0, 2, 0 )
  tick( tb )

  drive( tb, send_rdy=1 )
  assert beat( tb ) == ( 0x11111111, 0, 1, 0, 1 )
  tick( tb )

  drive( tb, send_rdy=1 )
  assert not tb.dut.ack.val


def test_ack_stall_backpressures_empty_headers_without_accumulation():
  tb = make_tb()

  drive( tb, header_val=1, header=0, ack_rdy=0 )
  tick( tb )
  assert tb.dut.ack.val

  # The completion slot is full, so another empty header is not accepted
  # and cannot manufacture an extra status bit.
  drive( tb, header_val=1, header=0, ack_rdy=0 )
  assert not tb.dut.recv_header.rdy
  assert not tb.dut.ack.rdy
  tick( tb )
  assert tb.dut.ack.val
  assert int( tb.dut.next_msg_id ) == 1

  drive( tb, ack_rdy=1 )
  assert tb.dut.ack.val
  tick( tb )
  assert not tb.dut.ack.val

  drive( tb, header_val=1, header=0, ack_rdy=1 )
  assert tb.dut.recv_header.rdy
  assert ack( tb ) == ( 0, 1, 0, 0 )
  tick( tb )
  assert int( tb.dut.next_msg_id ) == 2


@bitstruct
class StructHeader:
  len  : Bits8
  tag  : Bits8


def test_bitstruct_header_length_field():
  tb = ReaderTB( StructHeader, Bits16 )
  tb.elaborate()
  tb.apply( DefaultPassGroup( linetrace=False ) )
  tb.sim_reset()

  tb.dut.send.rdy @= 1
  tb.dut.ack.rdy @= 1
  tb.dut.error.rdy @= 1
  tb.dut.recv_header.msg @= StructHeader( 1, 0x5a )
  tb.dut.recv_header.val @= 1
  tb.dut.recv_data.msg @= 0xabcd
  tb.dut.recv_data.val @= 1
  tb.sim_eval_combinational()
  assert beat( tb ) == ( 0xabcd, 1, 1, 0, 0 )
  assert tb.dut.ack.val
  assert tb.dut.ack.msg == StructHeader( 1, 0x5a )
  assert int( tb.dut.ack_msg_id ) == 0
  assert int( tb.dut.ack_received ) == 1
  tick( tb )
