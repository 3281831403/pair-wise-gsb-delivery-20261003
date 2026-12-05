require "minitest/autorun"
require "benchmark/ips"
require "stringio"

# Local stand-in for the optional kalibera dependency. It records every
# resampling RNG it receives so that random-stream isolation can be checked
# directly instead of relying on an interval happening to change.
module Kalibera
  class Interval
    attr_reader :median, :error

    def initialize(median, error)
      @median = median
      @error = error
    end
  end

  class Data
    class << self
      attr_accessor :rngs
      attr_accessor :draws

      def reset!
        @rngs = []
        @draws = []
      end
    end

    def initialize(data, ranges)
      @data = data
      @ranges = ranges
    end

    def bootstrap_confidence_interval(iterations, confidence, rng = nil)
      record(rng)

      values = @data.values.first
      center = values.inject(:+) / values.size.to_f
      # Deterministic spread: seeded runs derive it from the first resampling
      # draw, unseeded runs fall back to a fixed fraction of the center.
      draw = draw(rng)
      spread = rng ? center * draw : center * 0.05
      Interval.new(center, spread)
    end

    def bootstrap_quotient(other, iterations, confidence, rng = nil)
      record(rng)

      ratio = other.bootstrap_center / bootstrap_center
      error = rng ? draw(rng) : 0.05
      [ratio - error, ratio, ratio + error]
    end

    def bootstrap_center
      values = @data.values.first
      values.inject(:+) / values.size.to_f
    end

    private

    def draw(rng)
      value = rng ? rng.rand(0.1) : nil
      self.class.draws ||= []
      self.class.draws << value
      value
    end

    def record(rng)
      self.class.rngs ||= []
      self.class.rngs << rng
    end
  end
end

class TestBootstrapReproducibility < Minitest::Test
  SAMPLES_A = [100.0, 102.0, 98.0, 101.0, 99.0]
  SAMPLES_B = [200.0, 198.0, 202.0, 201.0, 199.0]
  SAMPLES_C = [50.0, 52.0, 48.0, 51.0, 49.0]

  def setup
    @old_stdout = $stdout
    $stdout = StringIO.new
    Kalibera::Data.reset!
  end

  def teardown
    $stdout = @old_stdout
    Kalibera::Data.reset!
  end

  def bootstrap(samples, confidence = 95, seed: nil)
    Benchmark::IPS::Stats::Bootstrap.new(samples, confidence, :seed => seed)
  end

  def test_unseeded_keeps_legacy_contract_and_passes_no_rng
    bootstrap(SAMPLES_A)

    assert_equal [nil], Kalibera::Data.rngs
  end

  def test_seeded_interval_is_reproducible
    first = bootstrap(SAMPLES_A, seed: 42)
    second = bootstrap(SAMPLES_A, seed: 42)

    assert_equal first.central_tendency, second.central_tendency
    assert_equal first.error, second.error
  end

  def test_same_seed_same_interval_with_or_without_unrelated_report
    baseline_only = [bootstrap(SAMPLES_A, seed: 7), bootstrap(SAMPLES_B, seed: 7)]

    # An unrelated item C is inserted before A and its baseline.
    with_unrelated = [
      bootstrap(SAMPLES_C, seed: 7),
      bootstrap(SAMPLES_A, seed: 7),
      bootstrap(SAMPLES_B, seed: 7),
    ]

    assert_equal baseline_only.map(&:central_tendency), with_unrelated[1..2].map(&:central_tendency)
    assert_equal baseline_only.map(&:error), with_unrelated[1..2].map(&:error)
  end

  def test_reordering_reports_keeps_each_interval_stable
    one_order = [bootstrap(SAMPLES_A, seed: 9), bootstrap(SAMPLES_B, seed: 9)]
    other_order = [bootstrap(SAMPLES_B, seed: 9), bootstrap(SAMPLES_A, seed: 9)]

    a_one, b_one = one_order
    b_two, a_two = other_order

    assert_equal a_one.central_tendency, a_two.central_tendency
    assert_equal a_one.error, a_two.error
    assert_equal b_one.central_tendency, b_two.central_tendency
    assert_equal b_one.error, b_two.error
  end

  def test_different_seeds_are_different_computations
    first = bootstrap(SAMPLES_A, seed: 1)
    second = bootstrap(SAMPLES_A, seed: 2)

    refute_equal first.error, second.error
    assert_equal 1, first.stats_config[:seed]
    assert_equal 2, second.stats_config[:seed]
  end

  def test_each_resampling_gets_an_isolated_rng_seeded_from_the_seed
    bootstrap(SAMPLES_A, seed: 123)

    rngs = Kalibera::Data.rngs
    refute_empty rngs
    assert rngs.all? { |rng| rng.is_a?(Random) }

    expected = Random.new(123).rand(0.1)
    assert Kalibera::Data.draws.all? { |draw| draw == expected }
  end

  def test_seeded_report_does_not_consume_or_reset_host_randomness
    srand(2024)
    before = [rand, rand, rand]

    srand(2024)
    bootstrap(SAMPLES_A, seed: 555)
    after = [rand, rand, rand]

    assert_equal before, after
  end

  def test_unseeded_report_does_not_reset_host_randomness
    srand(77)
    before = [rand, rand]

    srand(77)
    bootstrap(SAMPLES_A)
    after = [rand, rand]

    assert_equal before, after
  end

  def test_slowdown_is_reproducible_and_isolated
    first_a = bootstrap(SAMPLES_A, seed: 31)
    first_baseline = bootstrap(SAMPLES_B, seed: 31)
    first_slowdown, first_error = first_a.slowdown(first_baseline)

    # Run an unrelated seeded statistic in between to advance nothing shared.
    bootstrap(SAMPLES_C, seed: 31)

    second_a = bootstrap(SAMPLES_A, seed: 31)
    second_baseline = bootstrap(SAMPLES_B, seed: 31)
    second_slowdown, second_error = second_a.slowdown(second_baseline)

    assert_equal first_slowdown, second_slowdown
    assert_equal first_error, second_error
  end

  def test_stats_config_records_method_and_configuration
    stats = bootstrap(SAMPLES_A, 90, seed: 88)

    assert_equal(
      {
        :method => :bootstrap,
        :confidence => 90.0,
        :iterations => 10_000,
        :seed => 88,
      },
      stats.stats_config
    )
  end

  def test_report_data_includes_stats_configuration
    report = Benchmark::IPS::Report.new
    stats = bootstrap(SAMPLES_A, seed: 42)
    report.add_entry("A", 1_000, 10, stats, 5)

    exported = report.data

    assert_equal :bootstrap, exported.first[:stats][:method]
    assert_equal 42, exported.first[:stats][:seed]

    # Re-reading the memoised export must not resample again.
    count = Kalibera::Data.rngs.size
    report.data
    assert_equal count, Kalibera::Data.rngs.size
  end

  def test_job_threads_seed_through_and_export_is_repeatable
    job = Benchmark::IPS::Job.new
    job.config(:stats => :bootstrap, :confidence => 95, :seed => 1234, :quiet => true)

    stats = job.create_stats(SAMPLES_A, 5_000, 10)

    assert_equal 1234, job.seed
    assert_equal 1234, stats.seed
    assert_equal :bootstrap, stats.stats_config[:method]

    recreated = job.create_stats(SAMPLES_A, 5_000, 10)
    assert_equal stats.error, recreated.error
  end

  def test_end_to_end_seeded_job_stays_isolated_and_records_configuration
    report = Benchmark.ips(:time => 0.001, :warmup => 0.001, :quiet => true) do |x|
      x.config(:stats => :bootstrap, :seed => 99)
      x.report("A") { 1 + 1 }
      x.report("B") { 2 + 2 }
    end

    assert(report.data.all? { |entry| entry[:stats][:seed] == 99 })
    assert(report.data.all? { |entry| entry[:stats][:method] == :bootstrap })

    # Every resampling received an isolated Random, never the global RNG.
    refute_empty Kalibera::Data.rngs
    assert(Kalibera::Data.rngs.all? { |rng| rng.is_a?(Random) })
  end
end
