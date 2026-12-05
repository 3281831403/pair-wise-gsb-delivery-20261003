# frozen_string_literal: true

require "minitest/autorun"
require "benchmark/ips"
require "stringio"
require "tmpdir"
require "json"

class TestJobHold < Minitest::Test
  def setup
    @old_stdout = $stdout
    $stdout = StringIO.new
    @dir = Dir.mktmpdir("benchmark-ips-job-hold")
    @path = File.join(@dir, "hold.json")
    @config = { warmup: 0.001, time: 0.001, quiet: true }
  end

  def teardown
    $stdout = @old_stdout
    FileUtils.remove_entry(@dir) if File.directory?(@dir)
  end

  def run_hold(plan, label, id, expects: %w[A B])
    Benchmark.ips(@config) do |job|
      job.report(label, id: id) { 1 + 1 }
      job.hold!(@path, plan: plan, expects: expects)
    end
  end

  def test_plan_completes_only_after_all_expected_contributions
    run_hold("plan-1", "same", "A")
    disk = JSON.parse(File.read(@path))
    assert_equal 1, disk["entries"].size

    run_hold("plan-1", "same", "B")
    disk = JSON.parse(File.read(@path))
    assert_equal 2, disk["entries"].size
    # a completed shared checkpoint is retained, not deleted
    assert File.exist?(@path)

    job = new_job_with_plan("plan-1")
    job.load_held_results
    assert job.all_results_have_been_run?
  end

  def test_same_label_from_another_plan_neither_overwrites_nor_completes
    run_hold("plan-1", "same", "A")
    run_hold("plan-1", "same", "B")
    run_hold("plan-2", "same", "A", expects: %w[A])

    disk = JSON.parse(File.read(@path))
    plan_one = disk["entries"].select { |entry| entry["plan"] == "plan-1" }
    plan_two = disk["entries"].select { |entry| entry["plan"] == "plan-2" }

    assert_equal 2, plan_one.size
    assert_equal 1, plan_two.size
    assert_equal "A", plan_two.first["id"]

    # plan-2's A cannot satisfy plan-1, and vice versa
    store = Benchmark::IPS::Job::HoldFile.load(@path)
    assert store.plan_complete?("plan-1")
    assert store.plan_complete?("plan-2")

    store.declare_plan("plan-x", %w[B])
    refute store.plan_complete?("plan-x")
  end

  def test_rerun_after_interruption_recognizes_existing_result
    run_hold("plan-1", "same", "A")
    before = JSON.parse(File.read(@path))["entries"].size

    # power loss and re-run of the identical contribution
    run_hold("plan-1", "same", "A")
    after = JSON.parse(File.read(@path))["entries"].size

    assert_equal before, after
  end

  def test_reopening_restores_distinct_same_labeled_entries
    run_hold("plan-1", "same", "A")
    run_hold("plan-1", "same", "B")

    job = new_job_with_plan("plan-1")
    job.load_held_results

    assert_equal 2, job.full_report.entries.size
    identities = job.full_report.entries.map(&:hold_identity)
    assert_equal %w[A B], identities.map { |identity| identity[:id] }.sort
    assert(identities.all? { |identity| identity[:plan] == "plan-1" })
  end

  def test_legacy_hold_file_is_read_and_preserved
    legacy = [
      { "item" => "old", "measured_us" => 99, "iter" => 3, "samples" => [1.0], "cycles" => 1 }
    ]
    File.write(@path, JSON.generate(legacy))

    report = Benchmark.ips(@config) do |job|
      job.report("fresh") { 2 * 2 }
      job.save!(@path)
    end

    labels = report.entries.map(&:label)
    assert_includes labels, "old"
    assert_includes labels, "fresh"

    raw = JSON.parse(File.read(@path))
    legacy_entries = raw["entries"].select { |entry| entry["source"] == "legacy" }
    assert_equal 1, legacy_entries.size
    assert_equal "old", legacy_entries.first["item"]
    assert_equal 99, legacy_entries.first["measured_us"]
  end

  def test_legacy_hold_without_plan_still_deletes_when_complete
    Benchmark.ips(@config) do |job|
      job.report("op1") { 1 + 1 }
      job.report("op2") { 1 + 1 }
      job.hold!(@path)
    end
    assert File.exist?(@path)

    Benchmark.ips(@config) do |job|
      job.report("op1") { 1 + 1 }
      job.report("op2") { 1 + 1 }
      job.hold!(@path)
    end
    refute File.exist?(@path)
  end

  private

  def new_job_with_plan(plan)
    job = Benchmark::IPS::Job.new
    job.config(@config)
    job.item("same", id: "A") { 1 + 1 }
    job.item("same", id: "B") { 1 + 1 }
    job.hold!(@path, plan: plan, expects: %w[A B])
    job
  end
end
