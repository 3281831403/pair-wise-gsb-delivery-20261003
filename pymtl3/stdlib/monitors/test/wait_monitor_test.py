from pymtl3 import *
from pymtl3.stdlib.monitors import WaitMonitor
from pymtl3.passes.backends.verilog.translation.VTranslator import VTranslator


def _tick( dut, cycles=1 ):
  for _ in range( cycles ):
    dut.sim_tick()


def _make( count_width=16 ):
  dut = WaitMonitor( count_width=count_width )
  dut.elaborate()
  dut.apply( DefaultPassGroup() )
  dut.sim_reset()
  return dut


def test_wall_and_active_are_independent():
  dut = _make()

  dut.start @= 1
  dut.sample_en @= 1
  _tick( dut )

  assert dut.current_wall_cycles == 1
  assert dut.current_active_cycles == 1

  dut.start @= 0
  _tick( dut, 2 )
  assert dut.current_wall_cycles == 3
  assert dut.current_active_cycles == 3

  dut.pause @= 1
  _tick( dut )
  assert dut.current_wall_cycles == 4
  assert dut.current_active_cycles == 3

  dut.pause @= 0
  _tick( dut )
  assert dut.current_wall_cycles == 5
  assert dut.current_active_cycles == 4

  dut.stop @= 1
  dut.reason_in @= 2
  _tick( dut )

  assert dut.report_valid == 1
  assert dut.report_wall == 5
  assert dut.report_active == 4
  assert dut.report_reason == 2


def test_end_cycle_is_not_charged_to_old_session():
  dut = _make()

  dut.start @= 1
  _tick( dut )
  dut.start @= 0

  _tick( dut, 2 )
  assert dut.current_wall_cycles == 3

  dut.stop @= 1
  dut.start @= 1
  dut.pause @= 1
  _tick( dut )

  assert dut.report_valid == 1
  assert dut.report_wall == 3
  assert dut.report_active == 3

  # The simultaneous start gets this cycle, and is paused.
  assert dut.current_wall_cycles == 1
  assert dut.current_active_cycles == 0


def test_saturation_does_not_wrap():
  dut = _make( count_width=3 )

  dut.start @= 1
  _tick( dut )
  dut.start @= 0
  _tick( dut, 8 )

  assert dut.current_wall_cycles == 7
  assert dut.current_active_cycles == 7
  assert dut.current_wall_saturated == 1
  assert dut.current_active_saturated == 1
  assert dut.current_saturated == 1

  dut.stop @= 1
  _tick( dut )
  assert dut.report_wall == 7
  assert dut.report_active == 7
  assert dut.report_saturated == 1


def test_saturation_is_visible_at_the_limit():
  dut = _make( count_width=3 )

  dut.start @= 1
  _tick( dut, 7 )
  dut.start @= 0

  assert dut.current_wall_cycles == 7
  assert dut.current_active_cycles == 7
  assert dut.current_saturated == 1


def test_pending_end_record_is_not_overwritten():
  dut = _make()

  dut.start @= 1
  _tick( dut )
  dut.start @= 0
  _tick( dut, 2 )
  dut.stop @= 1
  _tick( dut )
  dut.stop @= 0

  assert dut.report_valid == 1
  assert dut.report_wall == 3

  # A second session ends while the first record is unread.
  dut.start @= 1
  _tick( dut )
  dut.start @= 0
  _tick( dut, 4 )
  dut.stop @= 1
  _tick( dut )

  assert dut.report_overflow == 1
  assert dut.report_valid == 1
  assert dut.report_wall == 3

  dut.stop @= 0
  dut.report_ready @= 1
  _tick( dut )
  assert dut.report_valid == 0


def test_report_is_available_one_cycle_after_end():
  dut = _make()

  dut.start @= 1
  _tick( dut )
  dut.start @= 0
  _tick( dut, 2 )

  assert dut.report_valid == 0

  dut.stop @= 1
  _tick( dut )
  dut.stop @= 0

  assert dut.report_valid == 1
  assert dut.report_wall == 3
  assert dut.report_active == 3


def test_same_active_count_can_have_different_wall_count():
  dut = _make()

  # First interval: three sampled cycles plus five paused cycles.
  dut.start @= 1
  _tick( dut )
  dut.start @= 0
  _tick( dut, 2 )
  dut.pause @= 1
  _tick( dut, 5 )
  dut.pause @= 0
  dut.stop @= 1
  _tick( dut )
  dut.stop @= 0

  assert dut.report_wall == 8
  assert dut.report_active == 3

  dut.report_ready @= 1
  _tick( dut )
  assert dut.report_valid == 0

  # Second interval: the same number of sampled cycles, no pause.
  dut.start @= 1
  _tick( dut )
  dut.start @= 0
  _tick( dut, 2 )
  dut.stop @= 1
  _tick( dut )

  assert dut.report_wall == 3
  assert dut.report_active == 3


def test_cause_flags_select_a_default_reason():
  dut = _make()

  dut.start @= 1
  _tick( dut )
  dut.start @= 0
  _tick( dut, 2 )
  dut.timeout @= 1
  dut.stop @= 1
  _tick( dut )

  assert dut.report_reason == 2


def test_generated_rtl_is_translatable_without_latches():
  dut = WaitMonitor( count_width=3 )
  dut.elaborate()
  tr = VTranslator( dut )
  tr.translate( dut )

  assert "always_latch" not in tr.hierarchy.src
  assert "always_ff" in tr.hierarchy.src
