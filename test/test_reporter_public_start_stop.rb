# frozen_string_literal: true

require_relative 'test_reporter'

class TestReporterPublicStartStop < TestReporter
  # This class extends TestReporter so it includes all of the tests from
  # TestReporter plus any additional test_* cases below and it
  # overrides create_report to use the start/stop methods

  # This specifically tests the public API of the start and stop methods of the
  # MemoryProfiler module itself, and even does some extra tests exercising
  # edge case handling of `current_reporter` which is done in those methods.
  #
  # When something fails here, and not in the private api tests, then there is
  # something wrong specifically in the methods handling the `current_reporter`
  # that needs to be fixed.
  def create_report(options = {}, &profiled_block)
    profiled_block ||= -> { default_block }
    MemoryProfiler.start(options)
    profiled_block.call rescue nil
    MemoryProfiler.stop
  end

  def teardown
    super
    # A failing test must never leave active reporters behind, otherwise the
    # process wide allocation tracing and GC state leaks into later tests.
    MemoryProfiler::Reporter.reporters.clear
    ObjectSpace.trace_object_allocations_stop
    ObjectSpace.trace_object_allocations_clear
    GC.enable
  end

  def test_module_stop_with_no_start
    results = MemoryProfiler.stop
    assert_nil(results)
  end

  def test_module_nested_start_stop
    MemoryProfiler.start
    outer = MemoryProfiler::Reporter.current_reporter

    MemoryProfiler.start
    inner = MemoryProfiler::Reporter.current_reporter

    refute_equal(outer, inner)
    assert_equal(outer, MemoryProfiler::Reporter.reporters.first)

    inner_results = MemoryProfiler.stop
    assert_equal(outer, MemoryProfiler::Reporter.current_reporter)
    assert(inner_results.is_a?(MemoryProfiler::Results))

    default_block
    outer_results = MemoryProfiler.stop

    assert_nil(MemoryProfiler::Reporter.current_reporter)
    assert(outer_results.is_a?(MemoryProfiler::Results))
  end

  def test_exception_handling
    # This overrides and skips exception handling from the base TestReporter
  end
end
