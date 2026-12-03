require "minitest/autorun"
require "monitor"

require_relative "metametameta"

class TestParallelExecutor < Minitest::Test
  # do not parallelize this suite... it manages its own executors.

  class Latch
    def initialize count = 1
      @count = count
      @lock  = Monitor.new
      @cv    = @lock.new_cond
    end

    def release
      @lock.synchronize do
        @count -= 1 if @count > 0
        @cv.broadcast if @count == 0
      end
    end

    def await
      @lock.synchronize { @cv.wait_while { @count > 0 } }
    end
  end

  class RecordingReporter < Minitest::AbstractReporter
    attr_reader :prerecorded, :recorded

    def initialize
      super
      @prerecorded = []
      @recorded    = []
    end

    def prerecord klass, name
      @prerecorded << [klass, name]
    end

    def record result
      @recorded << result
    end
  end

  attr_accessor :executor, :reporter

  def setup
    super
    self.reporter = RecordingReporter.new
  end

  def teardown
    executor.shutdown if executor
    super
  end

  def run_executor jobs, size: 1, fail_fast: true
    self.executor = Minitest::Parallel::Executor.new size, fail_fast: fail_fast
    executor.start
    jobs.each { |job| executor << job }
    executor.shutdown
    self.executor = nil
  end

  def make_test_class &block
    Class.new FakeNamedTest do
      def self.runnable_methods
        []
      end

      class_eval(&block)
    end
  end

  def test_fail_fast_does_not_start_queued_jobs
    ran = Queue.new

    klass = make_test_class do
      define_method :test_a do
        ran << :a
        flunk "boom"
      end

      define_method :test_b do
        ran << :b
      end

      define_method :test_c do
        ran << :c
      end
    end

    run_executor [[klass, "test_a", reporter],
                  [klass, "test_b", reporter],
                  [klass, "test_c", reporter]]

    assert_equal :a, ran.pop
    assert_predicate ran, :empty?, "queued jobs must not start after a failure"

    assert_equal 3, reporter.recorded.size
    assert_equal [[klass, "test_a"], [klass, "test_b"], [klass, "test_c"]],
                 reporter.prerecorded

    a, b, c = reporter.recorded

    refute_predicate a, :passed?
    refute_predicate a, :skipped?, "the triggering failure stays a real failure"

    assert_predicate b, :skipped?
    assert_predicate c, :skipped?
    assert_match "#{klass.name}#test_a", b.failure.message
    assert_match "#{klass.name}#test_a", c.failure.message
  end

  def test_fail_fast_waits_for_in_flight_job
    in_flight = Latch.new
    finish_b  = Latch.new
    torn_down = Queue.new

    klass = make_test_class do
      define_method :test_a do
        in_flight.await
        flunk "boom"
      end

      define_method :test_b do
        in_flight.release
        finish_b.await
        assert true
      end

      define_method :after_teardown do
        super()
        torn_down << name
      end
    end

    self.executor = Minitest::Parallel::Executor.new 2, fail_fast: true
    executor.start
    executor << [klass, "test_a", reporter]
    executor << [klass, "test_b", reporter]

    shutdown = Thread.new { executor.shutdown }
    sleep 0.1 until reporter.recorded.any? { |r| !r.passed? }

    refute shutdown.join(0.1), "shutdown must wait for the in-flight job"

    finish_b.release
    shutdown.join
    self.executor = nil

    assert_equal 2, torn_down.size, "both jobs finish their teardown"
    assert_equal 2, reporter.recorded.size

    b = reporter.recorded.find { |r| r.name == "test_b" }
    assert_predicate b, :passed?
    refute_predicate b, :skipped?, "in-flight job is not counted as not-started"
  end

  def test_fail_fast_records_concurrent_failures
    both_started = Latch.new 2
    fail_now     = Latch.new

    klass = make_test_class do
      define_method :test_a do
        both_started.release
        fail_now.await
        flunk "boom a"
      end

      define_method :test_b do
        both_started.release
        fail_now.await
        flunk "boom b"
      end
    end

    self.executor = Minitest::Parallel::Executor.new 2, fail_fast: true
    executor.start
    executor << [klass, "test_a", reporter]
    executor << [klass, "test_b", reporter]

    both_started.await
    fail_now.release

    executor.shutdown
    self.executor = nil

    assert_equal 2, reporter.recorded.size
    reporter.recorded.each do |result|
      refute_predicate result, :passed?
      refute_predicate result, :skipped?,
                       "concurrent failures stay real failures"
    end
  end

  def test_fail_fast_stop_is_not_inherited_by_next_run
    klass = make_test_class do
      define_method :test_a do
        flunk "boom"
      end
    end

    ran = false

    klass2 = make_test_class do
      define_method :test_b do
        ran = true
        assert true
      end
    end

    self.executor = Minitest::Parallel::Executor.new 1, fail_fast: true

    executor.start
    executor << [klass, "test_a", reporter]
    executor.shutdown

    assert_predicate reporter.recorded.first, :failure
    assert_predicate executor, :stopped?

    executor.start
    refute_predicate executor, :stopped?
    executor << [klass2, "test_b", reporter]
    executor.shutdown
    self.executor = nil

    assert ran, "next run must not inherit the stop flag"
    assert_predicate reporter.recorded.last, :passed?
  end

  def test_default_executor_still_runs_queued_jobs_after_failure
    ran = Queue.new

    klass = make_test_class do
      define_method :test_a do
        ran << :a
        flunk "boom"
      end

      define_method :test_b do
        ran << :b
        assert true
      end
    end

    run_executor [[klass, "test_a", reporter],
                  [klass, "test_b", reporter]],
                 fail_fast: false

    assert_equal :a, ran.pop
    assert_equal :b, ran.pop

    a, b = reporter.recorded
    refute_predicate a, :passed?
    assert_predicate b, :passed?
  end
end
