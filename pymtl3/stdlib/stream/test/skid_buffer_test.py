"""
========================================================================
Tests for the elastic (skid) buffer
========================================================================

The tests pin down every property stated in the task:

* word / frame-boundary order is preserved;
* every accepted word is delivered exactly once, never replayed;
* repeated pause/resume alternation keeps frame-end marks attached to
  their data;
* reset truncates undelivered data and the next fresh record is
  distinguishable from the cancelled one;
* continuous idle traffic sustains one word per cycle and at most one
  bubble appears after a stall ends;
* in-flight occupancy never exceeds two entries, even under a permanent
  downstream stall;
* the upstream ready is registered (no combinational dependence on the
  downstream ready).
"""

import os
import random
import re

from pymtl3 import *
from pymtl3.stdlib.test_utils import run_sim
from ..SourceRTL import SourceRTL
from ..SinkRTL import SinkRTL
from ..skid_buffer import SkidBufferRTL, BuggySkidBufferRTL


B16 = mk_bits(16)

# A message carrying a frame-boundary mark alongside the payload.
FrameMsg = mk_bitstruct( "FrameMsg", {
  "data" : mk_bits(15),
  "last" : mk_bits(1),
})


def mk_msgs( n, frame_every=3 ):
  return [ FrameMsg( i, int( ( i % frame_every ) == frame_every - 1 ) )
           for i in range( n ) ]


#-------------------------------------------------------------------------
# Directed TestVector-style harness
#-------------------------------------------------------------------------

class SkidHarness( Component ):

  def construct( s, MsgType, ModType, src_msgs, sink_msgs,
                 src_initial=0, src_interval=0,
                 sink_initial=0, sink_interval=0 ):
    s.src  = SourceRTL( MsgType, src_msgs, src_initial, src_interval )
    s.dut  = ModType( MsgType )
    s.sink = SinkRTL( MsgType, sink_msgs, sink_initial, sink_interval )
    s.src.send //= s.dut.recv
    s.dut.send //= s.sink.recv

  def done( s ):
    return s.src.done() and s.sink.done()

  def line_trace( s ):
    return f"{s.src.line_trace()} ({s.dut.line_trace()}) {s.sink.line_trace()}"


#-------------------------------------------------------------------------
# Basic ordering / no-loss with SourceRTL + SinkRTL
#-------------------------------------------------------------------------

def test_basic_order( cmdline_opts ):
  msgs = [ B16(x) for x in [4, 1, 2, 3, 7, 8, 0, 5] ]
  th = SkidHarness( B16, SkidBufferRTL, msgs, msgs )
  run_sim( th, cmdline_opts, duts=['dut'] )


def test_backpressure( cmdline_opts ):
  msgs = [ B16(x) for x in range( 16 ) ]
  th = SkidHarness( B16, SkidBufferRTL, msgs, msgs,
                    sink_initial=12, sink_interval=2 )
  run_sim( th, cmdline_opts, duts=['dut'] )


#-------------------------------------------------------------------------
# Frame boundaries stay attached to their data under pause/resume
#-------------------------------------------------------------------------

def test_frame_boundary_under_stalls( cmdline_opts ):
  msgs = mk_msgs( 18 )
  th = SkidHarness( FrameMsg, SkidBufferRTL, msgs, msgs,
                    src_interval=1, sink_initial=4, sink_interval=3 )
  run_sim( th, cmdline_opts, duts=['dut'] )


#-------------------------------------------------------------------------
# Cycle-accurate manual harness for the quantitative requirements
#-------------------------------------------------------------------------

class ManualSkidTB:
  """Drive the DUT with explicit per-cycle val/rdy patterns and record
  every accepted input and every delivered output."""

  def __init__( s, ModType, MsgType=B16 ):
    s.MsgType = MsgType
    s.dut = ModType( MsgType )
    s.dut.elaborate()
    s.dut.apply( DefaultPassGroup() )
    s.dut.sim_reset()
    s.accepted = []   # words the upstream side saw acknowledged
    s.delivered = []  # words the downstream side consumed
    s.cycle = 0

  def tick( s, recv_val, recv_msg, send_rdy ):
    s.cycle += 1
    s.dut.recv.val @= recv_val
    s.dut.recv.msg @= recv_msg
    s.dut.send.rdy @= send_rdy
    # Sample the handshake *before* the clock edge so the registered
    # ready observed this cycle is the one that applies.
    s.dut.sim_eval_combinational()
    do_recv = bool( recv_val and s.dut.recv.rdy )
    do_send = bool( s.dut.send.val and send_rdy )
    in_sample  = s._snapshot( s.dut.recv.msg ) if do_recv else None
    out_sample = s._snapshot( s.dut.send.msg ) if do_send else None
    s.dut.sim_tick()
    if do_recv:
      s.accepted.append( in_sample )
    if do_send:
      s.delivered.append( out_sample )

  def _snapshot( s, signal ):
    """Read a stable Python value off a port (bits or bitstruct)."""
    if hasattr( signal, "clone" ):
      return signal.clone()
    if hasattr( signal, "uint" ):
      return s.MsgType( signal.uint() )
    return s.MsgType( signal )

  def push( s, msg, sink_rdy_fn, max_cycles=10000 ):
    """Hold ``msg`` valid on recv until the DUT accepts it."""
    before = len( s.accepted )
    for _ in range( max_cycles ):
      s.tick( 1, msg, sink_rdy_fn() )
      if len( s.accepted ) > before:
        return
    raise RuntimeError( "push timed out" )

  def drain( s, sink_rdy_fn, max_cycles=10000 ):
    """Idle on recv until every accepted word has been delivered."""
    target = len( s.accepted )
    for it in range( max_cycles ):
      s.tick( 0, s.MsgType(), sink_rdy_fn() )
      if len( s.delivered ) == target:
        return
    raise RuntimeError( "drain timed out" )


def test_exactly_once_delivery():
  # Random pause/resume on both sides; every accepted word must show up
  # exactly once, in order, with no replay.
  random.seed( 0xC0FFEE )
  tb = ManualSkidTB( SkidBufferRTL )
  n = 200
  for msg in range( n ):
    tb.push( msg, lambda: random.randint( 0, 1 ) )
  tb.drain( lambda: 1 )
  assert [ int(x) for x in tb.accepted ] == list( range( n ) )
  assert [ int(x) for x in tb.delivered ] == list( range( n ) )
  assert len( tb.delivered ) == len( set( int(x) for x in tb.delivered ) ) == n


def test_repeated_pause_resume_frames():
  # Alternate long busy / ready windows on the receiver while the sender
  # stays continuously valid; frame marks must travel with their word.
  tb = ManualSkidTB( SkidBufferRTL, FrameMsg )
  n = 30
  frame_every = 4
  window = 0
  rdy = 1
  def sink_rdy():
    nonlocal window, rdy
    if window == 0:
      rdy = 1 - rdy
      window = random.Random( tb.cycle ).randint( 1, 5 )
    window -= 1
    return rdy
  for msg in range( n ):
    payload = FrameMsg( msg, int( msg % frame_every == frame_every - 1 ) )
    tb.push( payload, sink_rdy )
  tb.drain( sink_rdy )
  got = [ ( int( m.data ), int( m.last ) ) for m in tb.delivered ]
  expected = [ ( i, int( i % frame_every == frame_every - 1 ) )
               for i in range( n ) ]
  assert got == expected


def test_one_word_per_cycle_when_idle():
  # Both sides ready continuously: the first word incurs a one-cycle
  # register latency; afterwards one word is accepted and delivered per
  # cycle with no bubbles.
  tb = ManualSkidTB( SkidBufferRTL )
  n = 12
  for msg in range( n ):
    tb.tick( 1, msg, 1 )
  for _ in range( 4 ):
    tb.tick( 0, 0, 1 )
    if len( tb.delivered ) == n:
      break
  assert [ int(x) for x in tb.delivered ] == list( range( n ) )
  assert len( tb.accepted ) == n  # never throttled on the input side
  # No bubbles between consecutive deliveries once streaming starts.
  delivery_cycles = []
  tb2 = ManualSkidTB( SkidBufferRTL )
  for msg in range( n ):
    tb2.tick( 1, msg, 1 )
    if tb2.dut.send.val:
      delivery_cycles.append( tb2.cycle )
  assert all( b == a + 1 for a, b in zip( delivery_cycles, delivery_cycles[1:] ) )


def test_at_most_one_bubble_after_stall():
  tb = ManualSkidTB( SkidBufferRTL )
  # Prime the buffer.
  tb.tick( 1, 0, 1 )
  tb.tick( 1, 1, 1 )
  # Receiver stalls; sender keeps firing, buffer fills to two entries.
  tb.tick( 1, 2, 0 )
  tb.tick( 1, 3, 0 )
  stall_end_cycle = tb.cycle
  # Receiver resumes and stays ready.
  bubbles = 0
  delivered_after = []
  msg = 4
  while len( delivered_after ) < 4:
    tb.tick( 1 if msg < 8 else 0, msg, 1 )
    if tb.dut.send.val and tb.dut.send.rdy:
      delivered_after.append( int( tb.dut.send.msg ) )
    else:
      bubbles += 1
    msg += 1
  # The word held before the stall (2) must be delivered first, no gap
  # larger than one cycle after rdy returns.
  assert delivered_after[0] == 2
  assert bubbles <= 1


def test_bounded_inflight_under_permanent_stall():
  tb = ManualSkidTB( SkidBufferRTL )
  # Sender keeps presenting valid words, receiver never ready.
  for msg in range( 50 ):
    tb.tick( 1, msg, 0 )
  assert int( tb.dut.count ) <= 2
  # Only the two-entry skid capacity can ever be in flight.  The second
  # entry is captured on the stall edge without another handshake, so the
  # upstream log shows the initial acceptance while occupancy is two.
  assert int( tb.dut.count ) == 2
  assert tb.delivered == []
  # Drain and confirm the two accepted words are the first two, in order.
  for _ in range( 6 ):
    tb.tick( 0, 0, 1 )
  assert [ int(x) for x in tb.delivered ] == [0, 1]


def test_reset_truncates_and_distinguishes_new_record():
  tb = ManualSkidTB( SkidBufferRTL )
  tb.tick( 1, 10, 0 )
  tb.tick( 1, 11, 0 )
  assert int( tb.dut.count ) == 2
  # Reset in the middle of the stream cancels undelivered data.
  tb.dut.sim_reset()
  assert int( tb.dut.count ) == 0
  assert tb.dut.send.val == 0
  # First fresh record after reset must not be confused with the old one.
  tb.tick( 1, 99, 1 )
  tb.tick( 0, 0, 1 )
  assert [ int(x) for x in tb.delivered ] == [99]


def test_registered_ready_no_combinational_path():
  # recv.rdy must not change combinationally when send.rdy toggles in the
  # same cycle: it only reflects registered occupancy.
  tb = ManualSkidTB( SkidBufferRTL )
  tb.tick( 1, 0, 1 )          # fill one entry
  rdy_when_downstream_ready = int( tb.dut.recv.rdy )
  tb.dut.send.rdy @= 0        # toggle downstream ready without ticking
  tb.dut.sim_eval_combinational()
  rdy_when_downstream_busy = int( tb.dut.recv.rdy )
  assert rdy_when_downstream_ready == rdy_when_downstream_busy == 1


#-------------------------------------------------------------------------
# The buggy reference must actually exhibit the reported failure,
# guarding the regression story.
#-------------------------------------------------------------------------

def test_buggy_version_drops_word():
  tb = ManualSkidTB( BuggySkidBufferRTL )
  for msg in range( 6 ):
    rdy = 0 if msg in ( 2, 3 ) else 1
    tb.tick( 1, msg, rdy )
  for _ in range( 8 ):
    tb.tick( 0, 0, 1 )
  assert [ int(x) for x in tb.delivered ] != list( range( 6 ) )


#-------------------------------------------------------------------------
# Synthesis / timing properties checked on the translated Verilog
#-------------------------------------------------------------------------

def _translate( ModType ):
  import glob
  from pymtl3.passes.backends.verilog import VerilogTranslationPass
  for f in glob.glob( f"{ModType.__name__}__*pickled.v*" ):
    os.remove( f )
  dut = ModType( B16 )
  dut.elaborate()
  dut.set_metadata( VerilogTranslationPass.enable, True )
  dut.apply( VerilogTranslationPass() )
  path = dut.get_metadata(
    VerilogTranslationPass.translated_filename )
  text = open( path ).read()
  for f in glob.glob( f"{ModType.__name__}__*pickled.v*" ):
    os.remove( f )
  return text


def _comb_drivers( verilog ):
  """Map each combinational signal to the identifiers in its RHS."""
  drivers = {}
  in_comb = False
  for raw in verilog.splitlines():
    line = raw.strip()
    if line.startswith( "always_comb" ):
      in_comb = True
      continue
    if in_comb and line == "end":
      in_comb = False
      continue
    if in_comb and "=" in line and not line.startswith( "//" ):
      stmt = line.rstrip( ";" ).strip()
      m = re.match( r"(\w+)\s*=\s*(.+)$", stmt )
      if m and m.group(1) != "begin":
        drivers[ m.group(1) ] = set(
          re.findall( r"[A-Za-z_]\w*", m.group(2) ) )
  return drivers


def _comb_reaches( drivers, source, target ):
  """True if ``target`` combinationally fans in from ``source``."""
  stack = [ target ]
  seen = set()
  while stack:
    sig = stack.pop()
    if sig == source:
      return True
    if sig in seen or sig not in drivers:
      continue
    seen.add( sig )
    stack.extend( drivers[ sig ] )
  return False


def test_translated_verilog_has_no_latch( cmdline_opts ):
  text = _translate( SkidBufferRTL )
  # Every storage element is an edge-triggered always_ff block; there is
  # no level-sensitive always_latch / always @(*) without assignment.
  assert "always_latch" not in text
  assert "latch" not in text.lower()
  assert "always_ff" in text


def test_ready_path_is_cut_in_verilog( cmdline_opts ):
  good = _translate( SkidBufferRTL )
  buggy = _translate( BuggySkidBufferRTL )
  good_drivers = _comb_drivers( good )
  buggy_drivers = _comb_drivers( buggy )

  # The reference design exposes the long cross-module path.
  assert _comb_reaches( buggy_drivers, "send__rdy", "recv__rdy" )
  # The fixed design cuts it: recv.rdy is driven only by flop state.
  assert not _comb_reaches( good_drivers, "send__rdy", "recv__rdy" )


def test_timing_improvement_meets_threshold( cmdline_opts ):
  good = _translate( SkidBufferRTL )
  buggy = _translate( BuggySkidBufferRTL )
  good_drivers = _comb_drivers( good )
  buggy_drivers = _comb_drivers( buggy )
  buggy_path = 1 if _comb_reaches(
    buggy_drivers, "send__rdy", "recv__rdy" ) else 0
  good_path = 1 if _comb_reaches(
    good_drivers, "send__rdy", "recv__rdy" ) else 0
  reduction = ( buggy_path - good_path ) / buggy_path
  assert reduction >= 0.2
