#!/usr/bin/ruby -w

$: << "." << "lib"

require "json"
require "minitest/autorun"
require "minitest/find_minimal_combination"
require "minitest/bisect"

class TestFindMinimalCombinationRecheck < Minitest::Test
  FOUR = %w[A B C D].freeze
  PAIR = %w[A C].freeze

  # [A,C] misses on its first observation and reproduces on the second.
  # Every singleton is stable, while the four-item baseline reproduces.

  def flaky_oracle calls
    lambda do |cells|
      calls[cells] += 1
      cells == FOUR || (cells == PAIR && calls[cells] > 1)
    end
  end

  def test_direct_finder_uses_default_bounded_recheck
    calls = Hash.new(0)
    found = ComboFinder.new.find_minimal_combination(
      FOUR, &flaky_oracle(calls)
    )

    assert_equal PAIR, found
    assert_equal 2, calls[PAIR]
  end

  def test_array_default_keeps_legacy_single_sample_behavior
    calls = Hash.new(0)
    found = FOUR.find_minimal_combination(&flaky_oracle(calls))

    assert_equal FOUR, found
    assert_equal 1, calls[PAIR]
  end

  def test_array_rechecks_are_opt_in
    calls = Hash.new(0)
    found = FOUR.find_minimal_combination(
      rechecks: 1, &flaky_oracle(calls)
    )

    assert_equal PAIR, found
    assert_equal 2, calls[PAIR]
  end

  def test_report_identifies_the_trial_that_observed_the_failure
    report = FOUR.find_minimal_combination_with_evidence(
      &flaky_oracle(Hash.new(0))
    )

    assert_equal PAIR, report.combination
    assert_equal :confirmed, report.status
    assert report.conclusive?

    evidence = report.hit_evidence.find { |x| x[:candidate] == PAIR }
    refute_nil evidence
    assert_equal [2], evidence[:hit_trials]
    assert_equal 2, evidence[:attempts]
    assert_empty report.insufficient_evidence
    assert JSON.parse(JSON.generate(report.to_h))
  end

  def test_first_sample_only_budget_is_explicitly_undetermined
    calls = Hash.new(0)
    report = FOUR.find_minimal_combination_with_evidence(
      rechecks: 0, &flaky_oracle(calls)
    )

    assert_equal FOUR, report.combination
    assert_equal :inconclusive, report.status
    assert_equal "undetermined", report.determination
    assert_match(/first run/, report.reason)
    assert_includes report.insufficient_evidence, PAIR
    refute report.hit_evidence.any? { |x| x[:candidate] == PAIR }
    assert_equal 1, calls[PAIR]
  end

  def test_unrelated_error_is_neither_a_miss_nor_a_target_hit
    attempts = Hash.new(0)
    oracle = lambda do |cells|
      attempts[cells] += 1
      raise "unrelated command boom" if cells == PAIR && attempts[cells] == 1
      cells == PAIR || cells == FOUR
    end

    report = FOUR.find_minimal_combination_with_evidence(&oracle)

    assert_equal PAIR, report.combination
    observation = report.observations.find { |x| x.candidate == PAIR }
    assert_equal %i[error hit], observation.verdicts
    assert_equal [2], observation.hit_trial_numbers
    assert report.conclusive?
    assert_equal ["unrelated command boom"],
                 report.error_trials.map { |x| x[:error_message] }
  end

  def test_always_erroring_judge_never_becomes_a_confirmed_hit
    oracle = lambda { |_cells| raise "command missing" }
    report = FOUR.find_minimal_combination_with_evidence(
      rechecks: 1, &oracle
    )

    assert_equal :inconclusive, report.status
    assert_empty report.hit_evidence
    assert_includes report.insufficient_evidence, PAIR
    assert_equal ["command missing"],
                 report.error_trials.map { |x| x[:error_message] }.uniq
  end

  def test_scope_key_partitions_cache_by_seed_and_failure
    base = ComboFinder::Scope.key_for(
      seed: 42, failures: %w[B#t A#t], mode: "normal"
    )
    other_seed = ComboFinder::Scope.key_for(
      seed: 7, failures: %w[B#t A#t], mode: "normal"
    )
    other_failure = ComboFinder::Scope.key_for(
      seed: 42, failures: %w[C#t], mode: "normal"
    )
    reordered = ComboFinder::Scope.key_for(
      seed: 42, failures: %w[A#t B#t], mode: "normal"
    )

    refute_equal base, other_seed
    refute_equal base, other_failure
    assert_equal base, reordered
  end

  def test_shared_cache_does_not_cross_seed_scopes
    cache = ComboFinder::Cache.new
    calls = Hash.new(0)
    oracle = lambda do |cells|
      calls[cells] += 1
      cells == PAIR || cells == FOUR
    end
    seed_one = ComboFinder::Scope.key_for seed: 1, failures: %w[K#bad]
    seed_two = ComboFinder::Scope.key_for seed: 2, failures: %w[K#bad]

    ComboFinder.new.find_minimal_combination(
      FOUR, rechecks: 0, cache: cache, scope: seed_one, &oracle
    )
    ComboFinder.new.find_minimal_combination(
      FOUR, rechecks: 0, cache: cache, scope: seed_two, &oracle
    )

    assert_equal 2, calls[PAIR]
    refute_same cache.scope_for(seed_one).seen,
                cache.scope_for(seed_two).seen
  end

  def test_shared_cache_can_resume_with_a_larger_budget
    cache = ComboFinder::Cache.new
    calls = Hash.new(0)
    oracle = flaky_oracle(calls)
    scope = ComboFinder::Scope.key_for seed: 9, failures: %w[K#bad]

    ComboFinder.new.find_minimal_combination(
      FOUR, rechecks: 0, cache: cache, scope: scope, &oracle
    )
    found = ComboFinder.new.find_minimal_combination(
      FOUR, rechecks: 1, cache: cache, scope: scope, &oracle
    )

    assert_equal PAIR, found
    assert_equal 2, calls[PAIR]
  end

  def test_hash_scope_is_normalized
    oracle = lambda { |cells| cells == PAIR || cells == FOUR }
    report = FOUR.find_minimal_combination_with_evidence(
      scope: { seed: 9, failure_type: %w[K#bad] }, &oracle
    )

    assert_equal [9, %w[K#bad], ""], report.scope.key
  end

  def test_order_reversing_case_keeps_observed_order
    ordered = %w[C A B D]
    seen = []
    oracle = lambda do |cells|
      seen << cells.dup
      cells == %w[C A] || cells == ordered
    end

    report = ordered.find_minimal_combination_with_evidence(&oracle)

    assert_equal %w[C A], report.combination
    assert_equal [%w[C A]], report.hit_evidence.map { |x| x[:candidate] }
    refute_includes seen, %w[A C]
    assert seen.all? { |cells| ordered_subsequence? ordered, cells }
    assert report.conclusive?
  end

  def test_bisect_derives_scope_and_replays_observed_order
    bisect = Minitest::Bisect.new
    scope = bisect.combo_scope(
      %w[--seed=9 --server 7], %w[C#test_x], false
    )
    assert_equal [9, %w[C#test_x], "inverted"], scope

    cmd = "minitest -Ilib test/x.rb --seed 7"
    observed = %w[C#test_z A#test_a]
    bad = %w[Z#test_bad]
    selector = bisect.build_re(observed + bad)

    assert_match(/C#\(\?:test_z\).*A#\(\?:test_a\)/, selector)
    built = bisect.reproduction_cmd cmd, observed, bad
    assert_includes built, "--seed 7"
    assert_includes built, "-n #{selector.shellescape}"
  end

  def test_count_helper_remains_single_pass_by_default
    calls = 0
    found, count = FOUR.find_minimal_combination_and_count do |cells|
      calls += 1
      cells == PAIR || cells == FOUR
    end

    assert_equal PAIR, found
    assert_equal calls, count
  end

  private

  def ordered_subsequence? original, candidate
    index = 0
    candidate.all? do |item|
      offset = original[index..]&.index(item)
      return false unless offset
      index += offset + 1
      true
    end
  end
end
