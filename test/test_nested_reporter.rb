# frozen_string_literal: true

require_relative 'test_helper'

# Nested profiling: an outer report wraps a whole operation while an inner
# report covers a single sub phase. Each reporter keeps its own scope and
# filters, and only the outermost reporter touches the process wide GC and
# ObjectSpace allocation tracing state.
class TestNestedReporter < Minitest::Test
  def teardown
    MemoryProfiler::Reporter.reporters.clear
    ObjectSpace.trace_object_allocations_stop
    ObjectSpace.trace_object_allocations_clear
    GC.enable
  end

  def marker_counts(results)
    results.allocated_objects_by_class.each_with_object({}) do |entry, counts|
      counts[entry[:data]] = entry[:count]
    end
  end

  def test_block_api_keeps_independent_scopes_and_filters
    retained = []

    outer = MemoryProfiler.report(trace: [NestedMarkerA, NestedMarkerB, NestedMarkerC]) do
      retained << NestedMarkerA.new

      inner = MemoryProfiler.report(trace: NestedMarkerB) do
        retained << NestedMarkerB.new
      end
      assert_equal(1, inner.total_allocated)
      assert_equal(1, inner.total_retained)
      assert_equal('NestedMarkerB', inner.allocated_objects_by_class[0][:data])

      retained << NestedMarkerC.new
    end

    assert_equal(3, outer.total_allocated)
    assert_equal(3, outer.total_retained)
    assert_equal(
      { 'NestedMarkerA' => 1, 'NestedMarkerB' => 1, 'NestedMarkerC' => 1 },
      marker_counts(outer)
    )
    assert_nil(MemoryProfiler::Reporter.current_reporter)
  end

  def test_start_stop_api_keeps_independent_scopes_and_filters
    retained = []

    MemoryProfiler.start(trace: [NestedMarkerA, NestedMarkerB, NestedMarkerC])
    retained << NestedMarkerA.new

    MemoryProfiler.start(trace: NestedMarkerB)
    retained << NestedMarkerB.new
    inner = MemoryProfiler.stop

    retained << NestedMarkerC.new
    outer = MemoryProfiler.stop

    assert_equal(1, inner.total_allocated)
    assert_equal(1, inner.total_retained)
    assert_equal('NestedMarkerB', inner.allocated_objects_by_class[0][:data])

    assert_equal(3, outer.total_allocated)
    assert_equal(3, outer.total_retained)
    assert_equal(
      { 'NestedMarkerA' => 1, 'NestedMarkerB' => 1, 'NestedMarkerC' => 1 },
      marker_counts(outer)
    )
    assert_nil(MemoryProfiler::Reporter.current_reporter)
  end

  def test_three_level_nesting_keeps_independent_scopes
    retained = []

    outer = MemoryProfiler.report(trace: [NestedMarkerA, NestedMarkerB, NestedMarkerC]) do
      retained << NestedMarkerA.new

      middle = MemoryProfiler.report(trace: [NestedMarkerA, NestedMarkerB, NestedMarkerC]) do
        retained << NestedMarkerB.new

        innermost = MemoryProfiler.report(trace: NestedMarkerC) do
          retained << NestedMarkerC.new
        end
        assert_equal(1, innermost.total_allocated)
        assert_equal(1, innermost.total_retained)
      end
      assert_equal(2, middle.total_allocated)
      assert_equal(2, middle.total_retained)
    end

    assert_equal(3, outer.total_allocated)
    assert_equal(3, outer.total_retained)
  end

  def test_inner_stop_keeps_process_wide_tracing_intact
    retained = []
    marker_after = nil

    MemoryProfiler.start(trace: [NestedMarkerA, NestedMarkerB, NestedMarkerC])
    retained << NestedMarkerA.new

    MemoryProfiler.start(trace: NestedMarkerB)
    retained << NestedMarkerB.new
    MemoryProfiler.stop

    marker_after = NestedMarkerC.new
    # The inner stop must not have cleared the process wide tracing table:
    # an object allocated afterwards still carries allocation metadata.
    refute_nil(ObjectSpace.allocation_generation(marker_after))
    retained << marker_after
    outer = MemoryProfiler.stop

    # ...and it is attributed to the outer report alongside A and B.
    assert_equal(3, outer.total_allocated)
    assert_equal(3, outer.total_retained)
  end

  def test_inner_stop_does_not_reenable_gc_for_outer_scope
    retained = []

    MemoryProfiler.start(trace: [NestedMarkerA, NestedMarkerB])
    retained << NestedMarkerA.new

    MemoryProfiler.start(trace: NestedMarkerB)
    retained << NestedMarkerB.new
    MemoryProfiler.stop

    # GC remains disabled until the outermost reporter stops.
    assert(GC.disable)

    outer = MemoryProfiler.stop
    assert_equal(2, outer.total_allocated)
    assert_equal(2, outer.total_retained)

    refute(GC.disable)
    GC.enable
  end

  def test_outermost_stop_restores_previously_enabled_gc
    refute(GC.disable, "GC starts enabled")
    GC.enable

    MemoryProfiler.report do
      MemoryProfiler.report do
        NestedMarkerB.new
      end
      NestedMarkerA.new
    end

    refute(GC.disable, "GC is enabled again once the outer report finishes")
    GC.enable
    assert_nil(MemoryProfiler::Reporter.current_reporter)
  end

  def test_outermost_stop_restores_previously_disabled_gc
    GC.disable

    begin
      MemoryProfiler.report do
        MemoryProfiler.report do
          NestedMarkerB.new
        end
        NestedMarkerA.new
      end

      assert(GC.disable, "GC stays disabled because it was disabled before profiling")
    ensure
      GC.enable
    end
  end

  def test_inner_exception_is_handled_by_outer_scope
    retained = []
    handled = nil

    outer = MemoryProfiler.report(trace: [NestedMarkerA, NestedMarkerB, NestedMarkerC]) do
      retained << NestedMarkerA.new

      begin
        MemoryProfiler.report do
          retained << NestedMarkerB.new
          raise "inner phase failed"
        end
      rescue RuntimeError => error
        handled = error
      end
      assert(handled, "the outer scope handles the inner exception itself")

      retained << NestedMarkerC.new
    end

    assert_equal(3, outer.total_allocated)
    assert_equal(3, outer.total_retained)
    assert_equal(
      { 'NestedMarkerA' => 1, 'NestedMarkerB' => 1, 'NestedMarkerC' => 1 },
      marker_counts(outer)
    )
    assert_nil(MemoryProfiler::Reporter.current_reporter)
  end

  def test_inner_exception_with_start_stop_preserves_outer_observations
    retained = []
    inner = nil

    MemoryProfiler.start(trace: [NestedMarkerA, NestedMarkerB, NestedMarkerC])
    retained << NestedMarkerA.new

    MemoryProfiler.start(trace: [NestedMarkerA, NestedMarkerB, NestedMarkerC])
    begin
      retained << NestedMarkerB.new
      raise "inner phase failed"
    rescue RuntimeError
      inner = MemoryProfiler.stop
    end

    assert_equal(1, MemoryProfiler::Reporter.reporters.size)
    assert(inner.is_a?(MemoryProfiler::Results))
    assert_equal(1, inner.total_allocated)

    retained << NestedMarkerC.new
    outer = MemoryProfiler.stop

    assert_equal(3, outer.total_allocated)
    assert_equal(3, outer.total_retained)
    assert_nil(MemoryProfiler::Reporter.current_reporter)
  end
end
