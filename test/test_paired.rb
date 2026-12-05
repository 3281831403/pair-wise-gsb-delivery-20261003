require "minitest/autorun"
require "benchmark/ips"
require "stringio"
require "json"

class TestPaired < Minitest::Test
  # Monotonic clock advanced explicitly by the benchmarked blocks.
  class FakeClock
    def initialize
      @time = 0.0
    end

    def now
      @time
    end

    def advance(us)
      @time += us
    end
  end

  def setup
    @old_stdout = $stdout
    $stdout = StringIO.new
  end

  def teardown
    $stdout = @old_stdout
  end

  def with_fake_clock(clock)
    timing = Benchmark::Timing
    original = timing.method(:now)
    timing.define_singleton_method(:now) { clock.now }
    yield
  ensure
    timing.define_singleton_method(:now, original)
  end

  # Two rounds of A and B: round 0 runs A then B, round 1 runs B then
  # A, and the second measurement of A raises.
  def test_paired_rounds_rotate_order_and_keep_unpaired_data
    clock = FakeClock.new
    calls = []
    a_calls = 0

    report = with_fake_clock(clock) do
      Benchmark.ips(:quiet => true) do |x|
        x.config(:warmup => 0, :time => 0.001)
        x.report("A") do
          a_calls += 1
          calls << "A"
          raise "boom" if a_calls == 2
          clock.advance(100.0)
        end
        x.report("B") do
          calls << "B"
          clock.advance(100.0)
        end
        x.paired!(:rounds => 2, :order => :alternate)
      end
    end

    # Real call order: round 0 is A,B; round 1 is B,A and A raises.
    assert_equal %w[A B B A], calls

    # Both entries keep their independent throughput results.
    assert_equal %w[A B], report.entries.map(&:label)
    assert_equal 1, report.entries[0].samples.size
    assert_equal 2, report.entries[1].samples.size

    # The incomplete round is still there, with its original number.
    paired_run = report.paired_run
    assert_equal [0, 1], paired_run.rounds.map(&:number)
    assert paired_run.round(0).complete?
    refute paired_run.round(1).complete?
    assert_equal [0], paired_run.complete_rounds.map(&:number)

    # Both item statuses of the interrupted round are readable.
    assert_equal :error, paired_run.round(1).status("A")
    assert_equal "boom", paired_run.round(1).error("A").message
    assert_equal :measured, paired_run.round(1).status("B")

    # Exported data shows which samples formed pairs: only round 0.
    # B's sample from round 1 is still there, explicitly unpaired.
    data = report.data
    assert_equal [{:round => 0, :ips => 10_000.0, :paired => true}],
                 data[0][:paired_samples]
    assert_equal [{:round => 0, :ips => 10_000.0, :paired => true},
                  {:round => 1, :ips => 10_000.0, :paired => false}],
                 data[1][:paired_samples]
  end

  def test_paired_json_export
    clock = FakeClock.new

    with_fake_clock(clock) do
      Benchmark.ips(:quiet => true) do |x|
        x.config(:warmup => 0, :time => 0.001)
        x.report("A") { clock.advance(100.0) }
        x.report("B") { clock.advance(100.0) }
        x.paired!(:rounds => 2)
        x.json! $stdout
      end
    end

    data = JSON.parse($stdout.string)
    assert_equal [{"round" => 0, "ips" => 10_000.0, "paired" => true},
                  {"round" => 1, "ips" => 10_000.0, "paired" => true}],
                 data[0]["paired_samples"]
  end

  # After an error the next round starts as a new independent round,
  # and re-running the job re-executes the same round numbers instead
  # of inventing new pairs.
  def test_round_after_error_and_reexecution
    clock = FakeClock.new
    calls = []
    a_calls = 0

    job = nil
    with_fake_clock(clock) do
      Benchmark.ips(:quiet => true) do |x|
        job = x
        x.config(:warmup => 0, :time => 0.001)
        x.report("A") do
          a_calls += 1
          calls << "A"
          raise "boom" if a_calls == 2
          clock.advance(100.0)
        end
        x.report("B") do
          calls << "B"
          clock.advance(100.0)
        end
        x.paired!(:rounds => 3, :order => :alternate)
      end

      paired_run = job.paired_run

      # Round 1 aborted on A; round 2 started fresh and completed.
      assert_equal %w[A B B A A B], calls
      assert_equal [0, 1, 2], paired_run.rounds.map(&:number)
      assert_equal [0, 2], paired_run.complete_rounds.map(&:number)

      # Re-running the job re-executes the same round numbers in place.
      calls.clear
      job.run
      assert_equal [0, 1, 2], paired_run.rounds.map(&:number)
      assert_equal [0, 1, 2], job.paired_run.rounds.map(&:number)
    end
  end

  def test_reexecuted_round_resets_in_place
    paired_run = Benchmark::IPS::Job::PairedRun.new(%w[A B], :alternate)

    round0 = paired_run.start_round(0)
    round0.record("A", 1.0, 1.0, 1)
    round0.record("B", 1.0, 1.0, 1)

    round1 = paired_run.start_round(1)
    round1.record("B", 1.0, 1.0, 1)
    round1.record_error("A", RuntimeError.new("boom"))

    assert_equal [0, 1], paired_run.rounds.map(&:number)
    refute paired_run.round(1).complete?

    # Re-executing round 1 resets it; no new round appears.
    retry_round = paired_run.start_round(1)
    assert_equal [0, 1], paired_run.rounds.map(&:number)
    assert_equal :pending, retry_round.status("A")
    assert_equal :pending, retry_round.status("B")

    retry_round.record("B", 2.0, 1.0, 1)
    retry_round.record("A", 2.0, 1.0, 1)
    assert retry_round.complete?
    assert_equal [0, 1], paired_run.complete_rounds.map(&:number)
  end

  def test_rotation_strategy
    paired_run = Benchmark::IPS::Job::PairedRun.new(%w[A B], :alternate)
    assert_equal %w[A B], paired_run.order_for(0)
    assert_equal %w[B A], paired_run.order_for(1)
    assert_equal %w[A B], paired_run.order_for(2)

    fixed = Benchmark::IPS::Job::PairedRun.new(%w[A B], :fixed)
    assert_equal %w[A B], fixed.order_for(0)
    assert_equal %w[A B], fixed.order_for(1)

    assert_raises(ArgumentError) do
      Benchmark::IPS::Job::PairedRun.new(%w[A B], :bogus)
    end
  end

  def test_warmup_does_not_consume_rounds
    clock = FakeClock.new

    report = with_fake_clock(clock) do
      Benchmark.ips(:quiet => true) do |x|
        x.config(:warmup => 0.001, :time => 0.001)
        x.report("A") { clock.advance(100.0) }
        x.report("B") { clock.advance(100.0) }
        x.paired!(:rounds => 2)
      end
    end

    # Formal rounds still start at 0; warmup shares no round numbers.
    assert_equal [0, 1], report.paired_run.rounds.map(&:number)
    assert report.paired_run.rounds.all?(&:complete?)
    assert_equal 10_000.0, report.entries[0].ips
  end

  def test_unpaired_report_is_unaffected
    report = Benchmark.ips(:quiet => true) do |x|
      x.config(:warmup => 0, :time => 0.001)
      x.report("A") { 1 + 1 }
    end

    assert_nil report.paired_run
    refute report.data.first.key?(:paired_samples)
  end
end
