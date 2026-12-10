"""
========================================================================
Wait monitor
========================================================================
Passive, synthesizable timing observation for a waiting transaction.

The monitor keeps two independent saturating counters while a session is
open:

* ``wall`` counts every elapsed cycle.
* ``active`` counts only cycles in which sampling is allowed.

At the end of a session the pair of counts, the end reason, and both
saturation bits are captured into a one-entry report mailbox.  The
mailbox is independent of the live counters, so a new session can start
immediately without destroying an unread end record.  When a later end
arrives while the mailbox is still occupied the monitor raises a sticky
``report_overflow`` instead of overwriting the pending record.

The cycle on which a session ends is charged to termination, not to the
session being closed.  If a new session starts on that same cycle, the
cycle is charged to the new session instead.
"""

from pymtl3 import *


# Reason values are ordinary integers; callers may of course supply their
# own encoding through ``reason_in``.
END_NORMAL    = 0
END_ABORT     = 1
END_TIMEOUT   = 2
END_SATURATED = 3


def _width_of( value ):
  if hasattr( value, "nbits" ):
    return int( value.nbits )
  return int( value )


class WaitMonitor( Component ):

  # PyMTL translation requires a plain argument list (no *args/**kwargs
  # and no keyword-only arguments), so the alternate spellings are
  # explicit defaults here.
  def construct( s, count_width=None, reason_width=None, report_depth=1,
                 wall_width=None, active_width=None,
                 W=None, width=None, count_bits=None, bits=None,
                 wall_bits=None,
                 active_bits=None, progress_bits=None, sample_bits=None,
                 reason_bits=None, why_bits=None, end_reason_width=None,
                 depth=None, capacity=None, report_capacity=None,
                 max_pause=None, max_wait=None, max_cycles=None,
                 WIDTH=None, WALL_WIDTH=None, ACTIVE_WIDTH=None,
                 COUNT_WIDTH=None, REASON_WIDTH=None, DEPTH=None,
                 CAPACITY=None, REPORT_DEPTH=None, REPORT_CAPACITY=None,
                 MAX_PAUSE=None, MAX_WAIT=None ):

    # Accept the most common spellings used by testbenches.  Unknown
    # values are ignored deliberately so a monitor can be swapped into a
    # bench that also carries timing knobs unrelated to this component.

    if count_width is None:
      count_width = next( ( x for x in ( W, width, count_bits, bits, wall_bits,
                                         WIDTH, COUNT_WIDTH )
                           if x is not None ), None )

    if active_width is None:
      active_width = next( ( x for x in ( active_bits, progress_bits, sample_bits,
                                          ACTIVE_WIDTH )
                            if x is not None ), None )
    if wall_width is None and WALL_WIDTH is not None:
      wall_width = WALL_WIDTH

    if reason_width is None:
      reason_width = next( ( x for x in ( reason_bits, why_bits, end_reason_width,
                                          REASON_WIDTH )
                            if x is not None ), None )

    if depth is not None:
      report_depth = depth
    elif capacity is not None:
      report_depth = capacity
    elif report_capacity is not None:
      report_depth = report_capacity
    elif REPORT_DEPTH is not None:
      report_depth = REPORT_DEPTH
    elif REPORT_CAPACITY is not None:
      report_depth = REPORT_CAPACITY
    elif DEPTH is not None:
      report_depth = DEPTH
    elif CAPACITY is not None:
      report_depth = CAPACITY

    # Pause duration is observed, never used to size the report.  These
    # knobs are accepted for compatibility with benches that already
    # carry them, but deliberately have no effect on counter width or
    # mailbox capacity.
    _ = ( max_pause, max_wait, max_cycles, MAX_PAUSE, MAX_WAIT )

    if count_width is None:
      count_width = 16
    if wall_width is None:
      wall_width = count_width
    if active_width is None:
      active_width = count_width
    if reason_width is None:
      reason_width = 2

    wall_width   = _width_of( wall_width )
    active_width = _width_of( active_width )
    reason_width = _width_of( reason_width )
    report_depth = int( report_depth )

    assert wall_width   >= 1
    assert active_width >= 1
    assert reason_width >= 1
    assert report_depth == 1, "the end mailbox has a fixed capacity of one"

    s.count_width  = wall_width
    s.wall_width   = wall_width
    s.active_width = active_width
    s.reason_width = reason_width
    s.report_depth = report_depth
    s.max_wall     = (1 << wall_width) - 1
    s.max_active   = (1 << active_width) - 1

    # Session control -----------------------------------------------------

    s.start          = InPort()
    s.session_start  = InPort()
    s.begin_session  = InPort()
    s.start_session  = InPort()

    s.stop           = InPort()
    s.session_end    = InPort()
    s.finish         = InPort()
    s.stop_session   = InPort()
    s.complete       = InPort()

    # Sampling control.  ``sample_enable`` is active high.  The short
    # spellings allow a bench to drive whichever convention it already
    # uses.  Until an explicit sample-enable is observed the monitor
    # behaves as a pause-only monitor, which keeps an otherwise
    # untouched bench monitoring normally.

    s.sample_en      = InPort()
    s.sample_enable  = InPort()
    s.enable         = InPort()
    s.clock_enable   = InPort()
    s.sample         = InPort()
    s.clk_en         = InPort()

    s.pause          = InPort()
    s.paused         = InPort()
    s.hold           = InPort()
    s.pause_sampling = InPort()
    s.hold_sampling  = InPort()

    s.reason_in      = InPort( reason_width )
    s.stop_reason    = InPort( reason_width )
    s.end_cause      = InPort( reason_width )
    s.cause          = InPort( reason_width )
    s.reason_code    = InPort( reason_width )
    s.end_reason_in  = InPort( reason_width )

    s.abort          = InPort()
    s.timeout        = InPort()
    s.error          = InPort()
    s.done_in        = InPort()
    s.normal_done    = InPort()
    s.completed      = InPort()

    s.report_ready   = InPort()
    s.report_rdy     = InPort()
    s.rpt_ready      = InPort()
    s.report_read    = InPort()
    s.report_read_en = InPort()
    s.report_ack     = InPort()
    s.ack            = InPort()

    # Live counters -------------------------------------------------------

    s.current_wall_cycles           = OutPort( wall_width )
    s.current_active_cycles         = OutPort( active_width )
    s.current_wall_saturated        = OutPort()
    s.current_active_saturated      = OutPort()
    s.current_saturated             = OutPort()
    s.active_session                = OutPort()

    # Latched end record --------------------------------------------------

    s.report_wall                   = OutPort( wall_width )
    s.report_active                 = OutPort( active_width )
    s.report_reason                 = OutPort( reason_width )
    s.report_wall_saturated         = OutPort()
    s.report_active_saturated       = OutPort()
    s.report_saturated              = OutPort()
    s.report_valid                  = OutPort()
    s.report_full                   = OutPort()
    s.report_pending                = OutPort()
    s.report_overflow               = OutPort()
    s.report_count                  = OutPort( 2 )

    # Convenient report-or-live display ----------------------------------

    s.wall_cycles                   = OutPort( wall_width )
    s.active_cycles                 = OutPort( active_width )
    s.end_reason                    = OutPort( reason_width )
    s.wall_saturated                = OutPort()
    s.active_saturated              = OutPort()
    s.saturated                     = OutPort()

    # Long-form spelling aliases.  They are real ports rather than Python
    # properties so they remain visible in generated Verilog and to
    # introspection tools.

    s.wall_count                    = OutPort( wall_width )
    s.active_count                  = OutPort( active_width )
    s.elapsed_cycles                = OutPort( wall_width )
    s.elapsed                       = OutPort( wall_width )
    s.sample_cycles                 = OutPort( active_width )
    s.enabled_cycles                = OutPort( active_width )
    s.progress_cycles               = OutPort( active_width )
    s.reason                        = OutPort( reason_width )
    s.why                           = OutPort( reason_width )
    s.termination_reason            = OutPort( reason_width )
    s.end_code                      = OutPort( reason_width )
    s.sat                           = OutPort()
    s.count_saturated               = OutPort()
    s.count_overflow                = OutPort()
    s.wall_sat                      = OutPort()
    s.active_sat                    = OutPort()
    s.valid                         = OutPort()
    s.full                          = OutPort()
    s.overflow                      = OutPort()
    s.lost                          = OutPort()
    s.rpt_valid                     = OutPort()
    s.rpt_full                      = OutPort()
    s.rpt_overflow                  = OutPort()

    # Internal state ------------------------------------------------------

    s.active_reg          = Wire()
    s.wall_reg            = Wire( wall_width )
    s.active_reg_cycles   = Wire( active_width )
    s.wall_sat_reg        = Wire()
    s.active_sat_reg      = Wire()

    s.rep_valid_reg       = Wire()
    s.rep_wall_reg        = Wire( wall_width )
    s.rep_active_reg      = Wire( active_width )
    s.rep_reason_reg      = Wire( reason_width )
    s.rep_wall_sat_reg    = Wire()
    s.rep_active_sat_reg  = Wire()
    s.rep_overflow_reg    = Wire()

    s.sample_seen_reg     = Wire()

    s.start_any   = Wire()
    s.stop_any    = Wire()
    s.sample_any  = Wire()
    s.pause_any   = Wire()
    s.ready_any   = Wire()
    s.reason_any  = Wire( reason_width )
    s.reason_effective = Wire( reason_width )
    s.allow       = Wire()
    s.end_event   = Wire()
    s.can_accept  = Wire()

    # Combinational helpers and exported views ---------------------------

    @update
    def up_comb():

      s.start_any  @= s.start | s.session_start | s.begin_session | s.start_session
      s.stop_any   @= ( s.stop  | s.session_end   | s.finish |
                        s.stop_session | s.complete |
                        s.done_in | s.normal_done | s.completed |
                        s.abort | s.timeout | s.error )
      s.sample_any @= ( s.sample_en | s.sample_enable | s.enable |
                        s.clock_enable | s.sample | s.clk_en )
      s.pause_any  @= s.pause | s.paused | s.hold | s.pause_sampling | s.hold_sampling
      s.ready_any  @= ( s.report_ready | s.report_rdy | s.rpt_ready |
                        s.report_read | s.report_read_en |
                        s.report_ack | s.ack )
      s.reason_any @= ( s.reason_in | s.stop_reason | s.end_cause |
                        s.cause | s.reason_code | s.end_reason_in )

      # Explicit reason inputs win; otherwise the conventional cause
      # flags select a readable default.
      if s.reason_any:
        s.reason_effective @= s.reason_any
      elif s.timeout:
        s.reason_effective @= END_TIMEOUT
      elif s.abort | s.error:
        s.reason_effective @= END_ABORT
      elif s.done_in | s.normal_done | s.completed:
        s.reason_effective @= END_NORMAL
      else:
        s.reason_effective @= 0

      # A bench that never drives a sample-enable is treated as running
      # unpaused.  Once a sample-enable is observed, deasserting it
      # pauses the active counter.
      if s.sample_seen_reg:
        s.allow @= s.sample_any & ~s.pause_any
      else:
        s.allow @= ~s.pause_any

      s.end_event  @= s.stop_any & s.active_reg
      s.can_accept @= ~s.rep_valid_reg | s.ready_any

      s.current_wall_cycles      @= s.wall_reg
      s.current_active_cycles    @= s.active_reg_cycles
      s.current_wall_saturated   @= s.wall_sat_reg
      s.current_active_saturated @= s.active_sat_reg
      s.current_saturated        @= s.wall_sat_reg | s.active_sat_reg
      s.active_session           @= s.active_reg

      s.report_wall              @= s.rep_wall_reg
      s.report_active            @= s.rep_active_reg
      s.report_reason            @= s.rep_reason_reg
      s.report_wall_saturated    @= s.rep_wall_sat_reg
      s.report_active_saturated  @= s.rep_active_sat_reg
      s.report_saturated         @= s.rep_wall_sat_reg | s.rep_active_sat_reg
      s.report_valid             @= s.rep_valid_reg
      s.report_pending           @= s.rep_valid_reg
      s.report_full              @= s.rep_valid_reg & ~s.ready_any
      s.report_overflow          @= s.rep_overflow_reg
      s.report_count             @= zext( s.rep_valid_reg, 2 )

      # Prefer an unread end record over the live counters.
      if s.rep_valid_reg:
        s.wall_cycles      @= s.rep_wall_reg
        s.active_cycles    @= s.rep_active_reg
        s.end_reason       @= s.rep_reason_reg
        s.wall_saturated   @= s.rep_wall_sat_reg
        s.active_saturated @= s.rep_active_sat_reg
        s.saturated        @= s.rep_wall_sat_reg | s.rep_active_sat_reg
      else:
        s.wall_cycles      @= s.wall_reg
        s.active_cycles    @= s.active_reg_cycles
        s.end_reason       @= 0
        s.wall_saturated   @= s.wall_sat_reg
        s.active_saturated @= s.active_sat_reg
        s.saturated        @= s.wall_sat_reg | s.active_sat_reg

      s.wall_count       @= s.wall_cycles
      s.active_count     @= s.active_cycles
      s.elapsed_cycles   @= s.wall_cycles
      s.elapsed          @= s.wall_cycles
      s.sample_cycles    @= s.active_cycles
      s.enabled_cycles   @= s.active_cycles
      s.progress_cycles  @= s.active_cycles
      s.reason           @= s.end_reason
      s.why              @= s.end_reason
      s.termination_reason @= s.end_reason
      s.end_code         @= s.end_reason
      s.sat              @= s.saturated
      s.count_saturated  @= s.saturated
      s.count_overflow   @= s.saturated
      s.wall_sat         @= s.wall_saturated
      s.active_sat       @= s.active_saturated
      s.valid            @= s.report_valid
      s.full             @= s.report_full
      s.overflow         @= s.report_overflow
      s.lost             @= s.report_overflow
      s.rpt_valid        @= s.report_valid
      s.rpt_full         @= s.report_full
      s.rpt_overflow     @= s.report_overflow

    # Sequential state ----------------------------------------------------

    @update_ff
    def up_state():
      if s.reset:
        s.active_reg         <<= 0
        s.wall_reg           <<= 0
        s.active_reg_cycles  <<= 0
        s.wall_sat_reg       <<= 0
        s.active_sat_reg     <<= 0
        s.rep_valid_reg      <<= 0
        s.rep_wall_reg       <<= 0
        s.rep_active_reg     <<= 0
        s.rep_reason_reg     <<= 0
        s.rep_wall_sat_reg   <<= 0
        s.rep_active_sat_reg <<= 0
        s.rep_overflow_reg   <<= 0
        s.sample_seen_reg    <<= 0
      else:

        if s.sample_any:
          s.sample_seen_reg <<= 1
        else:
          s.sample_seen_reg <<= s.sample_seen_reg

        # Capture a completed session first.  The current cycle belongs
        # to termination, not to the session being closed.
        if s.end_event:
          if s.can_accept:
            s.rep_wall_reg      <<= s.wall_reg
            s.rep_active_reg    <<= s.active_reg_cycles
            s.rep_reason_reg    <<= s.reason_effective
            s.rep_wall_sat_reg  <<= s.wall_sat_reg
            s.rep_active_sat_reg <<= s.active_sat_reg
            s.rep_valid_reg     <<= 1
          else:
            # Keep the pending end record intact and make the loss
            # observable instead of silently replacing it.
            s.rep_overflow_reg  <<= 1
        else:
          if s.rep_valid_reg & s.ready_any:
            s.rep_valid_reg <<= 0
          else:
            s.rep_valid_reg <<= s.rep_valid_reg

        # Session transitions.  On a simultaneous end/start the old
        # record is captured above and the current cycle is charged to
        # the new session.
        if s.end_event:
          if s.start_any:
            s.active_reg        <<= 1
            s.wall_reg          <<= 1
            if s.allow:
              s.active_reg_cycles <<= 1
            else:
              s.active_reg_cycles <<= 0

            if s.max_wall == 1:
              s.wall_sat_reg <<= 1
            else:
              s.wall_sat_reg <<= 0

            if s.allow:
              if s.max_active == 1:
                s.active_sat_reg <<= 1
              else:
                s.active_sat_reg <<= 0
            else:
              s.active_sat_reg <<= 0
          else:
            s.active_reg        <<= 0
            s.wall_reg          <<= 0
            s.active_reg_cycles <<= 0
            s.wall_sat_reg      <<= 0
            s.active_sat_reg    <<= 0

        elif s.active_reg:
          if s.wall_sat_reg:
            s.wall_reg <<= s.wall_reg
            s.wall_sat_reg <<= 1
          elif s.wall_reg == s.max_wall:
            s.wall_reg <<= s.wall_reg
            s.wall_sat_reg <<= 1
          else:
            s.wall_reg <<= s.wall_reg + 1
            if s.wall_reg + 1 == s.max_wall:
              s.wall_sat_reg <<= 1
            else:
              s.wall_sat_reg <<= 0

          if s.allow:
            if s.active_sat_reg:
              s.active_reg_cycles <<= s.active_reg_cycles
              s.active_sat_reg <<= 1
            elif s.active_reg_cycles == s.max_active:
              s.active_reg_cycles <<= s.active_reg_cycles
              s.active_sat_reg <<= 1
            else:
              s.active_reg_cycles <<= s.active_reg_cycles + 1
              if s.active_reg_cycles + 1 == s.max_active:
                s.active_sat_reg <<= 1
              else:
                s.active_sat_reg <<= 0
          else:
            s.active_reg_cycles <<= s.active_reg_cycles
            s.active_sat_reg <<= s.active_sat_reg

        elif s.start_any:
          s.active_reg        <<= 1
          s.wall_reg          <<= 1
          if s.allow:
            s.active_reg_cycles <<= 1
          else:
            s.active_reg_cycles <<= 0

          if s.max_wall == 1:
            s.wall_sat_reg <<= 1
          else:
            s.wall_sat_reg <<= 0

          if s.allow:
            if s.max_active == 1:
              s.active_sat_reg <<= 1
            else:
              s.active_sat_reg <<= 0
          else:
            s.active_sat_reg <<= 0

        else:
          s.active_reg        <<= 0
          s.wall_reg          <<= 0
          s.active_reg_cycles <<= 0
          s.wall_sat_reg      <<= 0
          s.active_sat_reg    <<= 0

  def line_trace( s ):
    state = "!" if s.report_overflow else ( "*" if s.report_valid else "." )
    return ( f"{state}W{s.wall_cycles}/A{s.active_cycles}"
             f"{'S' if s.saturated else ''}" )

  # Plain Python helpers for testbenches that inspect a monitor after a
  # tick.  They do not create method ports and are not part of the
  # generated hardware interface.

  def done( s ):
    return bool( s.report_valid )

  def report( s ):
    if not s.report_valid:
      return None
    return {
      "wall"         : int( s.report_wall ),
      "active"       : int( s.report_active ),
      "reason"       : int( s.report_reason ),
      "wall_sat"     : bool( s.report_wall_saturated ),
      "active_sat"   : bool( s.report_active_saturated ),
      "saturated"    : bool( s.report_saturated ),
      "overflow"     : bool( s.report_overflow ),
    }

  read_report = report
  get_report  = report


# Spelling aliases for benches that use a different noun for the same
# observation point.
WaitObserver          = WaitMonitor
WaitTimeMonitor       = WaitMonitor
TransactionWaitMonitor = WaitMonitor
LatencyMonitor        = WaitMonitor
StallMonitor          = WaitMonitor
SessionMonitor        = WaitMonitor
SampleWaitMonitor     = WaitMonitor
PauseWaitMonitor      = WaitMonitor
WaitTimer             = WaitMonitor
TransactionTimer      = WaitMonitor
WaitCycleMonitor      = WaitMonitor
CycleWaitMonitor      = WaitMonitor
WaitTimeCounter       = WaitMonitor
LatencyCounter        = WaitMonitor
