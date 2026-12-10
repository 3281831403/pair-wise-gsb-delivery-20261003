"""Tests for the cross-word 16-bit read assembly controller."""

from collections import deque

import random

import pytest

from pymtl3 import DefaultPassGroup

from ..CrossWordRead import CrossWordReadController, CrossWordReadStatus


OK = CrossWordReadStatus.OK
UNMAPPED = CrossWordReadStatus.UNMAPPED
REJECTED = CrossWordReadStatus.REJECTED


class CycleBench:
  """Direct cycle-accurate bench with a scripted tagged word memory."""

  def __init__(
    s,
    addr_nbits=16,
    num_entries=4,
    latency=1,
    words=None,
    delays=None,
    resp_ready=1,
    mem_req_ready=1,
  ):
    s.dut = CrossWordReadController(
      addr_nbits=addr_nbits,
      num_entries=num_entries,
    )
    s.dut.elaborate()
    s.dut.apply(DefaultPassGroup())
    s.dut.sim_reset()

    s.cycle = 0
    s.latency = latency
    s.words = dict( words or {} )
    s.delays = dict( delays or {} )
    if callable( resp_ready ):
      s.resp_ready_fn = resp_ready
    else:
      s.resp_ready_fn = lambda cycle, value=resp_ready: value
    s.mem_req_ready_value = mem_req_ready

    s.up_queue = deque()
    s.accepted = []
    s.physical_reads = []
    s.completions = []
    s.response_events = []
    s.response_sends = []
    s.num_requests = 0

  def add_read( s, req_id, byte_addr ):
    s.up_queue.append( ( req_id, byte_addr ) )
    s.num_requests += 1

  def inject_response( s, cycle, tag, data, status=OK ):
    s.response_events.append( {
      "ready_cycle": cycle,
      "tag": tag,
      "data": data,
      "status": status,
      "injected": True,
    } )

  def run( s, max_cycles=200 ):
    while len( s.completions ) < s.num_requests and s.cycle < max_cycles:
      s.step()

  def run_cycles( s, cycles ):
    for _ in range( cycles ):
      s.step()

  def _drive_inputs( s, req_valid=0, req_addr=0, req_id=0,
                     mem_resp_valid=0, mem_resp_id=0,
                     mem_resp_data=0, mem_resp_status=0 ):
    d = s.dut
    d.req_valid @= int( req_valid )
    d.req_addr @= int( req_addr )
    d.req_id @= int( req_id )
    d.resp_ready @= int( s.resp_ready_fn( s.cycle ) )
    d.mem_req_ready @= int( s.mem_req_ready_value )
    d.mem_resp_valid @= int( mem_resp_valid )
    d.mem_resp_id @= int( mem_resp_id )
    d.mem_resp_data @= int( mem_resp_data )
    d.mem_resp_status @= int( mem_resp_status )

  def step( s ):
    if s.up_queue:
      req_id, addr = s.up_queue[0]
      s._drive_inputs( req_valid=1, req_addr=addr, req_id=req_id )
    else:
      s._drive_inputs()

    event_index = None
    due = [
      ( index, event )
      for index, event in enumerate( s.response_events )
      if event["ready_cycle"] <= s.cycle
    ]
    if due:
      event_index, event = min( due, key=lambda item: item[1]["ready_cycle"] )
      s._drive_inputs(
        req_valid=1 if s.up_queue else 0,
        req_addr=s.up_queue[0][1] if s.up_queue else 0,
        req_id=s.up_queue[0][0] if s.up_queue else 0,
        mem_resp_valid=1,
        mem_resp_id=event["tag"],
        mem_resp_data=event["data"],
        mem_resp_status=event["status"],
      )
      event["sent_cycle"] = s.cycle
      s.response_sends.append( event )

    s.dut.sim_eval_combinational()

    if int( s.dut.req_valid ) and int( s.dut.req_ready ):
      req_id = int( s.dut.req_id )
      addr = int( s.dut.req_addr )
      s.accepted.append( ( s.cycle, req_id, addr ) )
      s.up_queue.popleft()

    if int( s.dut.mem_req_valid ) and int( s.dut.mem_req_ready ):
      tag = int( s.dut.mem_req_id )
      addr = int( s.dut.mem_req_addr )
      s.physical_reads.append( ( s.cycle, tag, addr ) )

      data, status = s.words.get( addr, ( 0xA000 | ( addr & 0x0FFF ), OK ) )
      delay = s.delays.get( addr, s.latency )
      s.response_events.append( {
        "ready_cycle": s.cycle + delay,
        "tag": tag,
        "data": data,
        "status": status,
        "injected": False,
      } )

    if int( s.dut.resp_valid ) and int( s.dut.resp_ready ):
      s.completions.append( (
        s.cycle,
        int( s.dut.resp_id ),
        int( s.dut.resp_data ),
        int( s.dut.resp_status ),
      ) )

    if event_index is not None and int( s.dut.mem_resp_ready ):
      s.response_events.pop( event_index )

    s.dut.sim_tick()
    s.cycle += 1


def test_aligned_read_issues_one_physical_word():
  bench = CycleBench( words={0: ( 0x1234, OK )} )
  bench.add_read( 1, 0x0000 )
  bench.run()

  assert bench.accepted == [ ( 0, 1, 0x0000 ) ]
  assert [ addr for _, _, addr in bench.physical_reads ] == [ 0 ]
  assert [ ( req_id, data, status )
           for _, req_id, data, status in bench.completions ] == [
    ( 1, 0x1234, OK )
  ]


def test_odd_cross_word_read_assembles_in_original_byte_order():
  bench = CycleBench( words={
    1: ( 0xBEEF, OK ),
    2: ( 0xDEAD, OK ),
  } )
  bench.add_read( 7, 0x0003 )
  bench.run()

  assert [ addr for _, _, addr in bench.physical_reads ] == [ 1, 2 ]
  assert len( { tag for _, tag, _ in bench.physical_reads } ) == 2
  assert [ ( req_id, data, status ) for _, req_id, data, status in bench.completions ] == [
    ( 7, 0xADBE, OK )
  ]

  second_response_cycle = max(
    event["sent_cycle"]
    for event in bench.response_sends
    if not event["injected"] and event["tag"] == bench.physical_reads[-1][1]
  )
  completion_cycle = bench.completions[0][0]
  assert 0 <= completion_cycle - second_response_cycle <= 2


def test_cross_read_remains_busy_until_both_halves_arrive():
  bench = CycleBench( words={
    1: ( 0xBEEF, OK ),
    2: ( 0xDEAD, OK ),
  } )
  bench.add_read( 7, 0x0003 )

  bench.run_cycles( 2 )
  assert int( bench.dut.resp_valid ) == 0

  bench.step()
  assert int( bench.dut.resp_valid ) == 0

  bench.step()
  assert int( bench.dut.resp_valid ) == 1

  bench.run()
  assert [ ( req_id, data, status )
           for _, req_id, data, status in bench.completions ] == [
    ( 7, 0xADBE, OK )
  ]


@pytest.mark.parametrize( "error_status", [ UNMAPPED, REJECTED ] )
def test_cross_word_neighbor_error_has_distinct_status( error_status ):
  bench = CycleBench( words={
    1: ( 0xBEEF, OK ),
    2: ( 0x0000, error_status ),
  } )
  bench.add_read( 9, 0x0003 )
  bench.run()

  assert [ addr for _, _, addr in bench.physical_reads ] == [ 1, 2 ]
  assert [ ( req_id, data, status ) for _, req_id, data, status in bench.completions ] == [
    ( 9, 0, error_status )
  ]


def test_base_word_error_is_reported_for_cross_read():
  bench = CycleBench( words={
    1: ( 0x0000, REJECTED ),
    2: ( 0xDEAD, OK ),
  } )
  bench.add_read( 12, 0x0003 )
  bench.run()

  assert bench.completions[-1][1:] == ( 12, 0, REJECTED )


def test_aligned_read_completes_independently_during_delayed_cross_error():
  bench = CycleBench(
    latency=1,
    delays={ 2: 3 },
    words={
      1: ( 0xBEEF, OK ),
      2: ( 0x0000, UNMAPPED ),
      8: ( 0xCAFE, OK ),
    },
  )
  bench.add_read( 10, 0x0003 )
  bench.add_read( 11, 0x0010 )
  bench.run()

  assert [ addr for _, _, addr in bench.physical_reads ] == [ 1, 2, 8 ]
  by_id = { req_id: ( cycle, data, status )
            for cycle, req_id, data, status in bench.completions }
  assert by_id[11] == ( 5, 0xCAFE, OK )
  assert by_id[10] == ( 6, 0, UNMAPPED )
  assert by_id[11][0] < by_id[10][0]


def test_two_outstanding_reads_keep_their_halves_separate():
  bench = CycleBench(
    latency=2,
    words={
      0: ( 0x1111, OK ),
      3: ( 0x2233, OK ),
      4: ( 0x4455, OK ),
      9: ( 0x9999, OK ),
    },
  )
  bench.add_read( 20, 0x0000 )
  bench.add_read( 21, 0x0007 )
  bench.add_read( 22, 0x0012 )
  bench.run( max_cycles=100 )

  by_id = { req_id: ( data, status )
            for _, req_id, data, status in bench.completions }
  assert by_id == {
    20: ( 0x1111, OK ),
    21: ( 0x5522, OK ),
    22: ( 0x9999, OK ),
  }
  assert sorted( addr for _, _, addr in bench.physical_reads ) == [ 0, 3, 4, 9 ]


def test_stable_aligned_stream_accepts_one_request_per_cycle():
  requests = [ ( 100 + i, 2 * i ) for i in range( 8 ) ]
  words = { i: ( 0x1000 + i, OK ) for i in range( 8 ) }
  bench = CycleBench( num_entries=4, latency=1, words=words )
  for req_id, addr in requests:
    bench.add_read( req_id, addr )
  bench.run( max_cycles=100 )

  accept_cycles = [ cycle for cycle, _, _ in bench.accepted ]
  assert accept_cycles == list( range( 8 ) )
  assert [ addr for _, _, addr in bench.physical_reads ] == list( range( 8 ) )
  assert len( bench.physical_reads ) == 8

  by_id = { req_id: data for _, req_id, data, status in bench.completions }
  assert by_id == { 100 + i: 0x1000 + i for i in range( 8 ) }
  assert all( status == OK for _, _, _, status in bench.completions )


def test_stale_tag_response_does_not_create_fake_completion():
  bench = CycleBench( num_entries=2, words={ 0: ( 0x1234, OK ) } )
  bench.add_read( 1, 0x0000 )
  bench.run()

  bench.inject_response( cycle=10, tag=8, data=0xFFFF, status=OK )
  bench.add_read( 2, 0x0000 )
  bench.run()
  bench.run_cycles( 8 )

  assert [ ( req_id, data, status )
           for _, req_id, data, status in bench.completions ] == [
    ( 1, 0x1234, OK ),
    ( 2, 0x1234, OK ),
  ]


def test_upstream_response_backpressure_holds_completion():
  bench = CycleBench(
    words={ 0: ( 0x4321, OK ) },
    resp_ready=lambda cycle: cycle >= 8,
  )
  bench.add_read( 31, 0x0000 )
  bench.run( max_cycles=50 )

  assert len( bench.completions ) == 1
  cycle, req_id, data, status = bench.completions[0]
  assert cycle == 8
  assert ( req_id, data, status ) == ( 31, 0x4321, OK )


@pytest.mark.parametrize( "seed", list( range( 12 ) ) )
def test_randomized_outstanding_reads_match_byte_order_reference( seed ):
  rng = random.Random( 0xC0FFEE + seed )
  word_memory = { word: rng.randrange( 0x10000 ) for word in range( 18 ) }
  word_responses = { word: ( data, OK )
                     for word, data in word_memory.items() }

  requests = []
  expected = {}
  expected_physical = []
  request_count = 24

  for req_id in range( 1, request_count + 1 ):
    addr = rng.randrange( 0, 32 )
    requests.append( ( req_id, addr ) )

    base_word = addr >> 1
    expected_physical.append( base_word )
    if addr & 1:
      neighbor_word = base_word + 1
      expected_physical.append( neighbor_word )
      expected_data = (
        ( word_memory[neighbor_word] & 0x00FF ) << 8
        | ( word_memory[base_word] >> 8 )
      )
    else:
      expected_data = word_memory[base_word]

    expected[req_id] = ( expected_data, OK )

  bench = CycleBench(
    num_entries=8,
    latency=rng.randint( 1, 4 ),
    words=word_responses,
  )
  for req_id, addr in requests:
    bench.add_read( req_id, addr )
  bench.run( max_cycles=2000 )

  assert len( bench.completions ) == request_count
  actual = {
    req_id: ( data, status )
    for _, req_id, data, status in bench.completions
  }
  assert actual == expected
  assert len( bench.physical_reads ) == len( expected_physical )
  assert sorted( addr for _, _, addr in bench.physical_reads ) == sorted(
    expected_physical
  )
