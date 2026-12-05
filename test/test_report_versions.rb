require "minitest/autorun"
require "benchmark/ips"
require "stringio"
require "json"

class TestReportVersions < Minitest::Test
  Report = Benchmark::IPS::Report

  # Deterministic stats computed from fixed samples.
  class FixedStats
    attr_reader :samples

    def initialize(samples)
      @samples = samples
    end

    def central_tendency
      @samples.inject(:+) / @samples.size.to_f
    end

    def error
      0.0
    end

    def error_percentage
      0.0
    end

    def overlaps?(_other)
      false
    end

    def speedup(baseline)
      [central_tendency / baseline.central_tendency, nil]
    end

    def slowdown(baseline)
      [baseline.central_tendency / central_tendency, nil]
    end

    def footer
      nil
    end
  end

  # IO-like writer that fires a trigger the first time it is written to,
  # simulating a consumer that causes a new publish mid-output.
  class FirstWriteTrigger
    def initialize(&trigger)
      @trigger = trigger
      @chunks = []
      @fired = false
    end

    def write(str)
      unless @fired
        @fired = true
        @trigger.call
      end
      @chunks << str
      str.bytesize
    end

    def content
      @chunks.join
    end
  end

  def stats(*samples)
    FixedStats.new(samples)
  end

  def setup
    @old_stdout = $stdout
    $stdout = StringIO.new
    @report = Report.new
  end

  def teardown
    $stdout = @old_stdout
  end

  def publish_ab
    @report.publish do |batch|
      batch.add("A", 1_000, 100, stats(100.0, 100.0), 10)
      batch.add("B", 1_000, 100, stats(50.0, 50.0), 10)
    end
  end

  def publish_replacement_a_and_c
    @report.publish do |batch|
      batch.add("A", 2_000, 200, stats(200.0, 200.0), 20)
      batch.add("C", 1_000, 100, stats(25.0, 25.0), 10)
    end
  end

  def test_publish_replaces_same_label_and_appends_new_entries
    publish_ab
    assert_equal 1, @report.version
    assert_equal %w[A B], @report.entries.map(&:label)

    publish_replacement_a_and_c

    assert_equal 2, @report.version
    assert_equal %w[B A C], @report.entries.map(&:label)
    assert_equal [50.0, 200.0, 25.0], @report.data.map { |row| row[:ips] }
  end

  def test_failed_batch_keeps_previous_version_and_number
    publish_ab

    boom = -> { raise "stats unavailable" }
    assert_raises(RuntimeError) do
      @report.publish do |batch|
        batch.add("C", 1_000, 100, stats(25.0), 10)
        batch.add("D", 1_000, 100, boom, 10)
      end
    end

    assert_equal 1, @report.version
    assert_equal %w[A B], @report.entries.map(&:label)
    assert_equal [100.0, 50.0], @report.data.map { |row| row[:ips] }
  end

  def test_snapshot_outputs_stay_on_pinned_version_while_active_moves_on
    publish_ab
    snapshot = @report.snapshot
    assert_equal 1, snapshot.version

    writer = FirstWriteTrigger.new { publish_replacement_a_and_c }

    snapshot.generate_json(writer)
    json = JSON.parse(writer.content)
    assert_equal %w[A B], json.map { |row| row["name"] }
    assert_equal [100.0, 50.0], json.map { |row| row["ips"] }

    comparison, = capture_io { snapshot.run_comparison(:fastest) }
    assert_match(/^A:\s+100\.0 i\/s$/, comparison)
    assert_match(/^B:\s+50\.0 i\/s - 2\.00x\s+slower$/, comparison)
    refute_match(/^C:/, comparison)

    assert_equal 1, snapshot.version
    assert_equal %w[A B], snapshot.entries.map(&:label)

    assert_equal 2, @report.version
    assert_equal %w[B A C], @report.entries.map(&:label)
    assert_equal [50.0, 200.0, 25.0], @report.data.map { |row| row[:ips] }
  end

  def test_data_returns_isolated_plain_arrays
    publish_ab
    snapshot = @report.snapshot

    data = @report.data
    data.each { |row| row[:name] = "polluted" }
    data.clear
    data << { :name => "intruder" }

    assert_equal %w[A B], @report.data.map { |row| row[:name] }
    assert_equal %w[A B], snapshot.data.map { |row| row[:name] }

    snap_data = snapshot.data
    snap_data.first[:ips] = -1
    snap_data.delete_if { true }

    assert_equal 100.0, snapshot.data.first[:ips]
    assert_equal 2, snapshot.data.size
  end

  def test_add_entry_still_works_and_replaces_in_order
    entry = @report.add_entry("A", 1_000, 100, stats(100.0), 10)
    assert_kind_of Report::Entry, entry
    assert_equal "A", entry.label

    @report.add_entry("B", 1_000, 100, stats(50.0), 10)
    @report.add_entry("A", 2_000, 200, stats(200.0), 20)

    assert_equal %w[B A], @report.entries.map(&:label)
    assert_equal [50.0, 200.0], @report.data.map { |row| row[:ips] }
    assert_equal 3, @report.version

    snapshot = @report.snapshot
    @report.add_entry("C", 1_000, 100, stats(25.0), 10)
    assert_equal %w[B A], snapshot.entries.map(&:label)
    assert_equal %w[B A C], @report.entries.map(&:label)
  end

  def test_publish_returns_snapshot_of_new_version
    publish_ab
    snapshot = publish_replacement_a_and_c

    assert_kind_of Report::Snapshot, snapshot
    assert_equal 2, snapshot.version
    assert_equal %w[B A C], snapshot.entries.map(&:label)
  end

  def test_publish_accepts_ready_entries
    entry = Report::Entry.new("A", 1_000, 100, stats(100.0), 10)
    @report.publish do |batch|
      batch << entry
    end

    assert_equal %w[A], @report.entries.map(&:label)
    assert_equal 1, @report.version
  end

  def test_slow_consumer_output_does_not_extend_publish_transaction
    publish_ab
    snapshot = @report.snapshot

    writer_started = Queue.new
    slow_writer = Class.new do
      define_method(:write) do |str|
        writer_started << true
        sleep 0.3
        str.bytesize
      end
    end.new

    output_thread = Thread.new { snapshot.generate_json(slow_writer) }
    writer_started.pop # wait until the consumer is stuck in its slow write

    started = Process.clock_gettime(Process::CLOCK_MONOTONIC)
    publish_replacement_a_and_c
    elapsed = Process.clock_gettime(Process::CLOCK_MONOTONIC) - started

    assert_operator elapsed, :<, 0.25
    assert_equal 2, @report.version
  ensure
    output_thread.join
  end
end
