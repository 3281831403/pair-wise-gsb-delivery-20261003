require "minitest/autorun"
require "benchmark/ips"
require "json"
require "tmpdir"

class TestMergeReport < Minitest::Test
  class OtherStats
    attr_reader :samples, :error

    def initialize(samples, measured_us, iterations)
      @samples = samples
      @error = 50_000.0
      @central = Benchmark::Timing::MICROSECONDS_PER_SECOND *
                 (iterations.to_f / measured_us)
    end

    def central_tendency
      @central
    end

    def error_percentage
      100.0 * @error / central_tendency
    end

    def overlaps?(_baseline)
      false
    end

    def slowdown(baseline)
      [central_tendency.to_f / baseline.central_tendency, 0.1]
    end

    def speedup(baseline)
      baseline.slowdown(self)
    end

    def footer
      nil
    end
  end

  def sd_entry(label, microseconds, iterations, samples, round_id)
    stats = Benchmark::IPS::Stats::SD.new(samples, microseconds, iterations)
    entry = Benchmark::IPS::Report::Entry.new(
      label, microseconds, iterations, stats, iterations
    )
    entry.round_id = round_id
    entry
  end

  def other_entry(label, microseconds, iterations, samples, round_id)
    stats = OtherStats.new(samples, microseconds, iterations)
    entry = Benchmark::IPS::Report::Entry.new(
      label, microseconds, iterations, stats, iterations
    )
    entry.round_id = round_id
    entry
  end

  def invalid_entry(label, round_id, microseconds = 0, iterations = 0)
    entry = Benchmark::IPS::Report::Entry.new(
      label, microseconds, iterations, nil, iterations
    )
    entry.round_id = round_id
    entry
  end

  def report_with_rounds
    report = Benchmark::IPS::Report.new
    report.retain_entry(sd_entry("op", 10, 100, [10_000_000.0], "round-1"))
    report.retain_entry(sd_entry("op", 90, 100, [1_111_111.1111], "round-2"))
    report.retain_entry(invalid_entry("op", "round-3"))
    report
  end

  def test_ordinary_report_keeps_last_result_for_reused_label
    report = Benchmark::IPS::Report.new
    first = sd_entry("op", 10, 100, [10_000_000.0], "round-1")
    second = sd_entry("op", 90, 100, [1_111_111.1111], "round-2")

    report.add_entry_object(first)
    report.add_entry_object(second)

    assert_equal 1, report.entries.size
    assert_same second, report.entries.first
    refute report.entries.first.merged?
  end

  def test_merge_recomputes_central_value_from_totals
    merged = report_with_rounds.merge_entries.entries.first

    assert merged.merged?
    assert_equal 2, merged.valid_round_count
    assert_equal 200, merged.iterations
    assert_equal 100, merged.microseconds
    assert_in_delta 2_000_000.0, merged.ips, 0.001
    assert_in_delta 2_000_000.0, merged.stats.central_tendency, 0.001
  end

  def test_merged_rounds_keep_original_values_and_noise
    merged = report_with_rounds.merge_entries.entries.first

    round_one, round_two = merged.rounds

    assert_equal "round-1", round_one.round_id
    assert_equal 100, round_one.iterations
    assert_equal 10, round_one.microseconds
    assert_in_delta 10_000_000.0, round_one.ips, 0.001
    assert_equal 0.0, round_one.error_percentage

    assert_equal "round-2", round_two.round_id
    assert_equal 100, round_two.iterations
    assert_equal 90, round_two.microseconds
    assert_in_delta 1_111_111.1111, round_two.ips, 0.01

    assert_equal 1, merged.exclusions.size
    exclusion = merged.exclusions.first
    assert_equal "round-3", exclusion[:round_id]
    assert_equal 0, exclusion[:iterations]
    assert_equal 0, exclusion[:microseconds]
    refute_empty exclusion[:reason]
  end

  def test_invalid_round_is_not_counted_as_zero_measurement
    merged = report_with_rounds.merge_entries.entries.first

    assert_equal 2, merged.valid_round_count
    assert_equal 200, merged.iterations
    assert_equal 100, merged.microseconds
  end

  def test_all_invalid_rounds_raise_instead_of_merging
    report = Benchmark::IPS::Report.new
    report.retain_entry(invalid_entry("op", "round-1"))
    report.retain_entry(invalid_entry("op", "round-2", 5, 0))

    error = assert_raises(ArgumentError) { report.merge_entries }
    assert_match(/no valid measurement/, error.message)
  end

  def test_remerging_same_round_does_not_double_totals
    report = report_with_rounds
    merged = report.merge_entries.entries.first

    again = Benchmark::IPS::Report.new
    merged.rounds.each { |round| again.retain_entry(round) }
    again.retain_entry(invalid_entry("op", "round-3"))

    remerged = again.merge_entries.entries.first

    assert_equal 200, remerged.iterations
    assert_equal 100, remerged.microseconds
    assert_equal 2, remerged.valid_round_count
    assert_in_delta 2_000_000.0, remerged.ips, 0.001
  end

  def test_merging_same_round_without_explicit_id_is_still_idempotent
    report = Benchmark::IPS::Report.new
    first = sd_entry("op", 10, 100, [10_000_000.0], nil)
    second = sd_entry("op", 90, 100, [1_111_111.1111], nil)
    report.retain_entry(first)
    report.retain_entry(second)

    merged = report.merge_entries.entries.first
    assert_equal ["round-1", "round-2"], merged.rounds.map(&:round_id)

    again = Benchmark::IPS::Report.new
    merged.rounds.each { |round| again.retain_entry(round) }
    remerged = again.merge_entries.entries.first

    assert_equal 200, remerged.iterations
    assert_equal 100, remerged.microseconds
    assert_equal 2, remerged.valid_round_count
  end

  def test_different_sampling_definitions_refuse_compatible_interval
    report = Benchmark::IPS::Report.new
    report.retain_entry(sd_entry("op", 10, 100, [10_000_000.0], "round-1"))
    report.retain_entry(other_entry("op", 90, 100, [1_111_111.0], "round-2"))

    assert_raises(Benchmark::IPS::Report::IncompatibleStatsError) do
      report.merge_entries
    end
  end

  def test_lenient_merge_synthesizes_only_explainable_rate
    report = Benchmark::IPS::Report.new
    report.retain_entry(sd_entry("op", 10, 100, [10_000_000.0], "round-1"))
    report.retain_entry(other_entry("op", 90, 100, [1_111_111.0], "round-2"))

    merged = report.merge_entries(strict: false).entries.first

    assert_instance_of Benchmark::IPS::Stats::Pooled, merged.stats
    assert_in_delta 2_000_000.0, merged.ips, 0.001
    assert_nil merged.stats.error
    assert_nil merged.error_percentage
    assert_match(/mixed sampling definitions/, merged.stats_basis)
    assert_match(/no interval/, merged.stats_basis)
    assert_kind_of String, merged.body
  end

  def test_single_valid_round_remains_ordinary_entry
    report = Benchmark::IPS::Report.new
    entry = sd_entry("op", 10, 100, [10_000_000.0], "round-1")
    report.retain_entry(entry)

    result = report.merge_entries.entries.first

    refute result.merged?
    assert_same entry, result
    assert_equal 100, result.iterations
    assert_equal 10, result.microseconds
    assert_in_delta 10_000_000.0, result.ips, 0.001
    assert_kind_of String, result.body
  end

  def test_json_export_import_keeps_merge_checkable
    Dir.mktmpdir do |dir|
      path = File.join(dir, "merged.json")
      merged_report = report_with_rounds.merge_entries
      merged_report.generate_json(path)

      restored = Benchmark::IPS::Report.from_json(File.read(path))
      entry = restored.entries.first

      assert entry.merged?
      assert_equal 200, entry.iterations
      assert_equal 100, entry.microseconds
      assert_in_delta 2_000_000.0, entry.ips, 0.001
      assert_equal 2, entry.valid_round_count

      round_one = entry.rounds.first
      assert_equal "round-1", round_one.round_id
      assert_equal 100, round_one.iterations
      assert_equal 10, round_one.microseconds
      assert_in_delta 10_000_000.0, round_one.ips, 0.001

      assert_equal "round-3", entry.exclusions.first[:round_id]
      assert_match(/standard deviation/, entry.stats_basis)
    end
  end

  def test_separate_export_import_round_trip_still_accounts
    report = report_with_rounds

    first_file = JSON.generate([Benchmark::IPS::Report.new.tap { |r|
      r.add_entry_object(report.entries[0])
    }.data.first])
    second_file = JSON.generate([Benchmark::IPS::Report.new.tap { |r|
      r.add_entry_object(report.entries[1])
    }.data.first])

    combined = Benchmark::IPS::Report.new
    [first_file, second_file].each do |document|
      Benchmark::IPS::Report.from_json(document).entries.each do |entry|
        combined.retain_entry(entry)
      end
    end
    combined.retain_entry(invalid_entry("op", "round-3"))

    merged = combined.merge_entries.entries.first

    assert_equal 200, merged.iterations
    assert_equal 100, merged.microseconds
    assert_in_delta 2_000_000.0, merged.ips, 0.001
  end

  def test_separate_files_without_round_ids_get_distinct_import_ids
    dir_rounds = [
      sd_entry("op", 10, 100, [10_000_000.0], nil),
      sd_entry("op", 90, 100, [1_111_111.1111], nil),
    ]

    documents = dir_rounds.map do |entry|
      single = Benchmark::IPS::Report.new
      single.add_entry_object(entry)
      data = single.data
      data.first.delete(:round_id)
      JSON.generate(data)
    end

    combined = Benchmark::IPS::Report.new
    documents.each do |document|
      Benchmark::IPS::Report.from_json(document).entries.each do |entry|
        combined.retain_entry(entry)
      end
    end

    merged = combined.merge_entries.entries.first
    assert_equal 2, merged.valid_round_count
    assert_equal 200, merged.iterations
    assert_equal 100, merged.microseconds
    assert_in_delta 2_000_000.0, merged.ips, 0.001
  end

  def test_reimporting_the_same_file_does_not_duplicate_rounds
    single = Benchmark::IPS::Report.new
    single.add_entry_object(sd_entry("op", 10, 100, [10_000_000.0], "stable-round"))
    document = JSON.generate(single.data)

    combined = Benchmark::IPS::Report.new
    2.times do
      Benchmark::IPS::Report.from_json(document).entries.each do |entry|
        combined.retain_entry(entry)
      end
    end

    merged = combined.merge_entries.entries.first
    assert_equal 100, merged.iterations
    assert_equal 10, merged.microseconds
    assert(!merged.merged? || merged.valid_round_count == 1)
  end

  def test_merge_summary_documents_statistical_basis
    merged = report_with_rounds.merge_entries

    assert_match(/statistical basis: standard deviation/, merged.merge_summary)
    assert_match(/round-1/, merged.merge_summary)
    assert_match(/round-2/, merged.merge_summary)
    assert_match(/excluded round-3/, merged.merge_summary)
  end

  def test_in_place_merge_and_non_mutating_merge_agree
    report = report_with_rounds

    in_place = report.dup
    in_place.merge_entries!

    assert_equal 1, in_place.entries.size
    assert in_place.entries.first.merged?
    assert_equal 3, report.entries.size

    merged = report.merge_entries
    assert_equal 3, report.entries.size
    assert_equal merged.entries.first.iterations, in_place.entries.first.iterations
    assert_equal merged.entries.first.microseconds, in_place.entries.first.microseconds
  end

  def test_held_results_format_still_imports
    held = [
      {
        "item" => "op",
        "measured_us" => 10,
        "iter" => 100,
        "samples" => [10_000_000.0],
        "cycles" => 100,
      },
    ]

    report = Benchmark::IPS::Report.from_data(held)
    entry = report.entries.first

    assert_equal "op", entry.label
    assert_equal 100, entry.iterations
    assert_equal 10, entry.microseconds
    assert_in_delta 10_000_000.0, entry.ips, 0.001
  end
end
