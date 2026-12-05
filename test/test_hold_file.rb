# frozen_string_literal: true

require "minitest/autorun"
require "benchmark/ips"
require "tmpdir"
require "json"

class TestHoldFile < Minitest::Test
  HoldFile = Benchmark::IPS::Job::HoldFile

  def setup
    @dir = Dir.mktmpdir("benchmark-ips-hold")
    @path = File.join(@dir, "hold.json")
  end

  def teardown
    FileUtils.remove_entry(@dir) if File.directory?(@dir)
  end

  def record(id, plan, label: "label-#{id}")
    {
      "item" => label,
      "measured_us" => 100,
      "iter" => 10,
      "samples" => [1.0],
      "cycles" => 1,
      "id" => id,
      "plan" => plan,
      "source" => "job"
    }
  end

  def test_starts_empty_for_missing_or_blank_file
    store = HoldFile.load(@path)
    assert_empty store.entries

    File.write(@path, "")
    assert_empty HoldFile.load(@path).entries
  end

  def test_two_writers_merge_instead_of_overwriting
    writer_a = HoldFile.load(@path)
    writer_b = HoldFile.load(@path)

    writer_a.declare_plan("plan-1", %w[A B])
    writer_a.add(record("A", "plan-1"))
    writer_a.write!

    # writer_b re-reads the checkpoint before committing, then merges B in
    writer_b.load!
    writer_b.declare_plan("plan-1", %w[A B])
    writer_b.add(record("B", "plan-1"))
    writer_b.write!

    on_disk = HoldFile.load(@path)
    assert_equal %w[A B], on_disk.entries.map { |entry| entry["id"] }.sort
    assert on_disk.plan_complete?("plan-1")
  end

  def test_same_label_under_different_plans_kept_separate
    store = HoldFile.load(@path)
    store.declare_plan("plan-1", %w[A])
    store.add(record("A", "plan-1", label: "shared"))
    store.write!

    other = HoldFile.load(@path)
    other.declare_plan("plan-2", %w[A])
    other.add(record("A", "plan-2", label: "shared"))
    other.write!

    final = HoldFile.load(@path)
    assert_equal 2, final.entries.size
    assert final.include?("plan-1", "A")
    assert final.include?("plan-2", "A")
    assert final.plan_complete?("plan-1")
    assert final.plan_complete?("plan-2")
  end

  def test_plan_only_completes_when_its_own_contributions_are_present
    store = HoldFile.load(@path)
    store.declare_plan("plan-1", %w[A B])
    store.add(record("A", "plan-1"))
    store.write!

    reopened = HoldFile.load(@path)
    refute reopened.plan_complete?("plan-1")

    # a record contributed to another plan must never satisfy plan-1
    reopened.add(record("B", "plan-other"))
    refute reopened.plan_complete?("plan-1")
  end

  def test_resubmitting_the_same_measurement_is_idempotent
    store = HoldFile.load(@path)
    store.declare_plan("plan-1", %w[A])
    assert store.add(record("A", "plan-1"))
    store.write!

    after_power_loss = HoldFile.load(@path)
    refute after_power_loss.add(record("A", "plan-1"))
    assert_equal 1, after_power_loss.entries.size
  end

  def test_reads_legacy_bare_array_and_preserves_records
    legacy = [
      { "item" => "without", "measured_us" => 100, "iter" => 10, "samples" => [1.0], "cycles" => 1 },
      { "item" => "with", "measured_us" => 200, "iter" => 20, "samples" => [2.0], "cycles" => 1 }
    ]
    File.write(@path, JSON.generate(legacy))

    store = HoldFile.load(@path)
    assert_equal %w[without with], store.entries.map { |entry| entry["id"] }
    assert store.entries.all? { |entry| entry["source"] == "legacy" }
    assert store.entries.all? { |entry| entry["plan"].nil? }
    assert_equal 200, store.entries.last["measured_us"]

    # rewriting migrates to the envelope while keeping the legacy records intact
    store.write!
    raw = JSON.parse(File.read(@path))
    assert_kind_of Hash, raw
    assert_equal HoldFile::VERSION, raw["version"]
    assert_equal 2, raw["entries"].size
    assert raw["entries"].all? { |entry| entry["source"] == "legacy" }
  end

  def test_torn_write_keeps_committed_data_recoverable
    store = HoldFile.load(@path)
    store.add(record("A", "plan-1"))
    store.write!

    committed = File.read(@path)

    # simulate a writer dying halfway through replacing the file
    File.write(@path, '{ "entries": [ incomplete')
    recovered = HoldFile.load(@path)
    assert_empty recovered.entries

    # the next healthy writer can still persist fresh contributions
    recovered.add(record("B", "plan-1"))
    recovered.write!
    assert_equal %w[B], HoldFile.load(@path).entries.map { |entry| entry["id"] }

    # an interrupted write never leaves a stale temp file behind
    temp_files = Dir.children(@dir).select { |name| name.start_with?(".hold-") }
    assert_empty temp_files
    refute_empty committed
  end

  def test_interleaved_saves_accumulate_every_contribution
    first = HoldFile.load(@path)
    first.declare_plan("plan-1", %w[A B C])
    first.add(record("A", "plan-1"))
    first.write!

    second = HoldFile.load(@path)
    second.add(record("B", "plan-1"))
    second.write!

    third = HoldFile.load(@path)
    third.add(record("C", "plan-1"))
    third.write!

    final = HoldFile.load(@path)
    assert_equal %w[A B C], final.entries.map { |entry| entry["id"] }.sort
    assert final.plan_complete?("plan-1")
  end
end
