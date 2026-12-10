import pytest

from pymtl3 import Bits32, DefaultPassGroup

from ..mailbox import Mailbox1EntryRTL, MailboxRTL


def make_dut( num_entries=2 ):
  dut = MailboxRTL( Bits32, num_entries=num_entries )
  dut.elaborate()
  dut.apply( DefaultPassGroup() )
  dut.sim_reset()
  return dut


def tick( dut, put_en=0, put_msg=0, get_en=0, get_msg=0, deq_en=0 ):
  dut.put.en  @= put_en
  dut.put.msg @= Bits32( put_msg )
  dut.get.en  @= get_en
  dut.get.msg @= Bits32( get_msg )
  dut.deq.en  @= deq_en
  dut.sim_tick()


def test_mailbox_empty_is_distinct_from_zero():
  dut = make_dut()

  assert dut.put.rdy == 1
  assert dut.get.rdy == 0
  assert dut.count == 0

  tick( dut, put_en=1, put_msg=0 )

  assert dut.put.rdy == 1
  assert dut.get.rdy == 1
  assert dut.get.ret == 0
  assert dut.count == 1


def test_mailbox_identical_puts_are_each_accepted():
  dut = make_dut()

  tick( dut, put_en=1, put_msg=7 )
  assert dut.count == 1
  tick( dut, put_en=1, put_msg=7 )
  assert dut.count == 2

  # The full mailbox must not silently replace an accepted message.
  tick( dut, put_en=1, put_msg=7 )
  assert dut.count == 2
  assert dut.put.rdy == 0


def test_mailbox_get_replaces_with_new_value():
  dut = make_dut()

  tick( dut, put_en=1, put_msg=11 )
  assert dut.get.ret == 11

  tick( dut, get_en=1, get_msg=22 )
  assert dut.count == 1
  assert dut.get.ret == 22


@pytest.mark.parametrize( "same_value", [ False, True ] )
def test_mailbox_concurrent_put_and_get_acknowledge_independently( same_value ):
  dut = make_dut()

  old_msg = 3
  put_msg = 3 if same_value else 4
  new_msg = 3 if same_value else 5

  tick( dut, put_en=1, put_msg=old_msg )

  dut.put.en  @= 1
  dut.put.msg @= Bits32( put_msg )
  dut.get.en  @= 1
  dut.get.msg @= Bits32( new_msg )
  dut.sim_eval_combinational()

  assert dut.put.rdy == 1
  assert dut.get.rdy == 1
  assert dut.get.ret == old_msg

  dut.sim_tick()

  assert dut.count == 2
  assert dut.deq.ret == put_msg

  tick( dut, deq_en=1 )
  assert dut.deq.ret == new_msg


def test_mailbox_stalled_get_holds_result_and_contents():
  dut = make_dut()

  tick( dut, put_en=1, put_msg=9 )
  tick( dut, put_en=1, put_msg=10 )

  assert dut.get.rdy == 1
  assert dut.get.ret == 9

  # A put that fills the last slot must not disturb the pending get result.
  tick( dut, put_en=1, put_msg=11 )
  assert dut.put.rdy == 0
  assert dut.get.ret == 9
  assert dut.count == 2


def test_full_mailbox_put_and_get_acknowledge_one_winner():
  dut = make_dut()

  tick( dut, put_en=1, put_msg=1 )
  tick( dut, put_en=1, put_msg=2 )

  dut.put.en  @= 1
  dut.put.msg @= Bits32( 3 )
  dut.get.en  @= 1
  dut.get.msg @= Bits32( 4 )
  dut.sim_eval_combinational()

  assert dut.put.rdy == 0
  assert dut.get.rdy == 1
  assert dut.get.ret == 1

  dut.sim_tick()

  assert dut.count == 2
  assert dut.deq.ret == 2
  tick( dut, deq_en=1 )
  assert dut.deq.ret == 4


def test_full_mailbox_put_and_plain_deq_can_both_succeed():
  dut = make_dut()

  tick( dut, put_en=1, put_msg=1 )
  tick( dut, put_en=1, put_msg=2 )

  dut.put.en  @= 1
  dut.put.msg @= Bits32( 3 )
  dut.deq.en  @= 1
  dut.sim_eval_combinational()

  assert dut.put.rdy == 1
  assert dut.deq.rdy == 1
  assert dut.deq.ret == 1

  dut.sim_tick()

  assert dut.count == 2
  assert dut.deq.ret == 2
  tick( dut, deq_en=1 )
  assert dut.deq.ret == 3


def test_mailbox_reset_clears_pending_result():
  dut = make_dut()

  tick( dut, put_en=1, put_msg=12 )
  assert dut.get.rdy == 1
  assert dut.get.ret == 12

  dut.sim_reset()

  assert dut.put.rdy == 1
  assert dut.get.rdy == 0
  assert dut.count == 0
  assert dut.get.ret == 0


def test_single_entry_mailbox_get_replace_throughput():
  dut = make_dut( num_entries=1 )

  tick( dut, put_en=1, put_msg=0 )

  expected = 0
  for replacement in range( 1, 5 ):
    tick( dut, get_en=1, get_msg=replacement )
    assert dut.count == 1
    assert dut.get.ret == replacement
    expected = replacement

  assert expected == 4
  assert issubclass( Mailbox1EntryRTL, MailboxRTL )


@pytest.mark.parametrize( "num_entries", [ 1, 2, 3, 5 ] )
def test_mailbox_capacity_bounds( num_entries ):
  dut = make_dut( num_entries=num_entries )

  for i in range( num_entries ):
    assert dut.put.rdy == 1
    tick( dut, put_en=1, put_msg=i )
    assert dut.count == i + 1

  assert dut.put.rdy == 0
  tick( dut, put_en=1, put_msg=99 )
  assert dut.count == num_entries
