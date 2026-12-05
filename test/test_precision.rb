require "minitest/autorun"
require "benchmark/ips"
require "stringio"
require "tmpdir"

# A fully scripted clock so precision behaviour does not depend on machine
# load or wall-clock timing. The benchmark block calls #tick once per batch;
# Timing.now is then served values that match each batch's start/end and the
# loop continuation check.
class ScriptedClock
  attr_reader :batch_calls

  # @param durations [Array<Float, nil>] microseconds advanced per batch.
  #   A nil or 0 duration means the clock does not advance (frozen window).
  # @param window_seconds [Numeric] configured window length.
  def initialize(durations, window_seconds)
    @durations = durations.dup
    @window_us = window_seconds * Benchmark::Timing::MICROSECONDS_PER_SECOND
    @current = 0.0
    @batch_calls = 0
  end

  def now
    @current
  end

  def add_second(t, seconds)
    t + (seconds * Benchmark::Timing::MICROSECONDS_PER_SECOND)
  end

  def time_us(before, after)
    after - before
  end

  # Called by the benchmark block; scripts the clock for one batch.
  def tick
    @batch_calls += 1
    duration = @durations.shift.to_f
    @current += duration
  end
end

class TestPrecision < Minitest::Test
  STABLE_RATES = [100.0, 101.0, 99.0, 100.0, 100.0, 100.0]
  UNSTABLE_RATES = [50.0, 150.0, 50.0, 150.0, 50.0, 150.0]

  # With cycles == 1, a batch taking `us` microseconds yields
  # 1_000_000 / us iterations per second.
  def durations_for(rates)
    rates.map { |rate| Benchmark::Timing::MICROSECONDS_PER_SECOND / rate }
  end

  def run_precision(rates, frozen_indices: [], **options)
    durations = durations_for(rates)
    frozen_indices.each { |index| durations[index] = 0.0 }
    window_seconds = options.fetch(:window, 1e-9)
    clock = ScriptedClock.new(durations, window_seconds)

    job = Benchmark::IPS::Job.new
    job.quiet = true
    job.config({
      :warmup => 0,
      :time => options.fetch(:time, 6),
      :precision => options.fetch(:precision, 0.05),
      :window => options.fetch(:window, 1e-9),
      :min_windows => options.fetch(:min_windows, 3),
      :max_windows => options.fetch(:max_windows, 6),
    })
    job.item("scripted") { clock.tick }

    timing = Benchmark::Timing
    original_now = timing.method(:now)
    timing.define_singleton_method(:now) { clock.now }
    original_add = timing.method(:add_second)
    timing.define_singleton_method(:add_second) { |t, s| clock.add_second(t, s) }
    original_time = timing.method(:time_us)
    timing.define_singleton_method(:time_us) { |b, a| clock.time_us(b, a) }

    begin
      job.run
    ensure
      timing.define_singleton_method(:now) { |*a| original_now.call(*a) }
      timing.define_singleton_method(:add_second) { |*a| original_add.call(*a) }
      timing.define_singleton_method(:time_us) { |*a| original_time.call(*a) }
    end

    [job.full_report.entries.first, clock]
  end

  def test_stable_item_converges_at_minimum_window
    entry, clock = run_precision(STABLE_RATES)

    assert_equal :converged, entry.status
    assert_equal 3, entry.valid_windows.size
    assert_equal 3, entry.windows.size
    assert_equal 0, entry.no_progress_windows
    assert_equal 3, clock.batch_calls
    assert_in_delta 100.0, entry.ips, 2.0
  end

  def test_unstable_item_exhausts_budget
    entry, clock = run_precision(UNSTABLE_RATES)

    assert_equal :max_windows, entry.status
    assert_equal 6, entry.windows.size
    assert_equal 6, entry.valid_windows.size
    assert_equal 6, clock.batch_calls
    # The aggregate rate is total iterations / total time: equal counts at
    # 50 and 150 i/s give a harmonic-style mean around 75, not the 100 mean.
    assert_in_delta 75.0, entry.ips, 1.0
    assert_match(/window budget/, entry.status_note)
  end

  def test_each_window_is_one_observation_regardless_of_batches
    entry, _ = run_precision(STABLE_RATES)

    # One batch per window here, so samples and windows line up 1:1, and the
    # window rate is exactly the single-batch rate.
    assert_equal entry.windows.size, entry.window_rates.size
    entry.windows.each do |window|
      assert_equal 1, window.measurements_us.size
      assert_equal window.iterations, window.cycles
    end
  end

  def test_multiple_batches_in_a_window_still_count_as_one_observation
    # Each batch at 100 i/s takes 10_000 us; a 15_000 us window fits two.
    batch_us = Benchmark::Timing::MICROSECONDS_PER_SECOND / 100.0
    durations = Array.new(8, batch_us)
    clock = ScriptedClock.new(durations, 0.015)

    timing = Benchmark::Timing
    original_now = timing.method(:now)
    original_add = timing.method(:add_second)
    original_time = timing.method(:time_us)
    timing.define_singleton_method(:now) { clock.now }
    timing.define_singleton_method(:add_second) { |t, s| clock.add_second(t, s) }
    timing.define_singleton_method(:time_us) { |b, a| clock.time_us(b, a) }

    job = Benchmark::IPS::Job.new
    job.quiet = true
    job.config(:warmup => 0, :time => 6, :precision => 0.05,
               :window => 0.015, :min_windows => 3, :max_windows => 4)
    job.item("multi") { clock.tick }

    begin
      job.run
    ensure
      timing.define_singleton_method(:now) { |*a| original_now.call(*a) }
      timing.define_singleton_method(:add_second) { |*a| original_add.call(*a) }
      timing.define_singleton_method(:time_us) { |*a| original_time.call(*a) }
    end

    entry = job.full_report.entries.first
    assert_equal :converged, entry.status
    assert_equal 3, entry.valid_windows.size
    assert_equal 3, entry.window_rates.size
    assert_equal 6, clock.batch_calls
    entry.windows.each do |window|
      assert_equal 2, window.measurements_us.size
      assert_equal 2 * window.cycles, window.iterations
    end
  end

  def test_frozen_clock_window_is_not_a_valid_observation
    # First window frozen, then three stable windows. Budget of 6 attempts.
    rates = [100.0, 101.0, 99.0, 100.0, 100.0, 100.0]
    entry, _clock = run_precision(rates, frozen_indices: [0])

    assert_equal :converged, entry.status
    assert_equal 1, entry.no_progress_windows
    assert_equal 3, entry.valid_windows.size
    assert_equal 4, entry.window_attempts
    # The frozen batch still ran once but produced no timed measurement.
    frozen = entry.windows.none? { |window| window.index == 1 }
    assert frozen
    assert_equal [2, 3, 4], entry.windows.map(&:index)
  end

  def test_minimum_windows_is_respected
    # Tight threshold, but only two windows allowed before three would be needed.
    rates = [100.0, 100.0, 100.0, 100.0]
    entry, _ = run_precision(rates, :min_windows => 3, :max_windows => 3)

    assert_equal 3, entry.valid_windows.size
    # Convergence is only ever evaluated on/after the third valid window.
    assert_equal :converged, entry.status
  end

  def test_last_decision_data_is_available
    entry, _ = run_precision(UNSTABLE_RATES)

    rates = entry.window_rates
    assert_equal 6, rates.size
    last_three = rates.last(3)
    mean = Benchmark::Timing.mean(last_three)
    cv = Benchmark::Timing.stddev(last_three, mean) / mean
    assert_operator cv, :>, 0.05
  end

  def test_invalid_precision_options_raise
    job = Benchmark::IPS::Job.new
    job.config(:precision => 0.05, :min_windows => 5, :max_windows => 3)
    assert_raises(ArgumentError) { job.resolve_precision_options! }

    job = Benchmark::IPS::Job.new
    job.config(:precision => -1)
    assert_raises(ArgumentError) { job.resolve_precision_options! }
  end

  def test_fixed_duration_mode_is_unchanged
    job = Benchmark::IPS::Job.new
    job.quiet = true
    job.config(:warmup => 0, :time => 0.001)
    refute job.precision?

    # resolve is a no-op without precision
    job.resolve_precision_options!
    assert_nil job.precision
  end

  def test_partial_report_distinguishes_settled_and_in_flight
    window = Benchmark::IPS::Job::Window.new(2, 1, [1000.0], 1)
    stats = Benchmark::IPS::Stats::SD.new([1000.0], 1000.0, 1)
    entry = Benchmark::IPS::Report::Entry.new(
      "partial", 1000.0, 1, stats, 1,
      :status => :max_windows, :windows => [window], :no_progress_windows => 1
    )
    in_flight = Benchmark::IPS::Job::Window.new(3, 1, [], 0)
    entry.interrupt!(in_flight)

    assert_equal :interrupted, entry.status
    assert_equal 1, entry.windows.size
    refute_nil entry.in_flight_window
    assert_equal 3, entry.in_flight_window.index
    assert_match(/window 3 did not finish/, entry.status_note)
    assert_match(/1 window\(s\) settled/, entry.status_note)
  end

  def test_held_report_round_trips_window_ledger
    Dir.mktmpdir do |dir|
      path = File.join(dir, "held.json")
      window = Benchmark::IPS::Job::Window.new(1, 1, [1000.0], 1)
      stats = Benchmark::IPS::Stats::SD.new([1000.0], 1000.0, 1)

      job = Benchmark::IPS::Job.new
      job.quiet = true
      job.hold!(path)
      job.full_report.add_entry("item", 1000.0, 1, stats, 1,
        :status => :converged, :windows => [window], :no_progress_windows => 0)
      job.save_held_results

      loaded = Benchmark::IPS::Job.new
      loaded.quiet = true
      loaded.hold!(path)
      loaded.load_held_results

      entry = loaded.full_report.entries.first
      assert_equal :converged, entry.status
      assert_equal 1, entry.windows.size
      assert_equal 1, entry.windows.first.index
      assert_in_delta 1000.0, entry.windows.first.measured_us
    end
  end
end
