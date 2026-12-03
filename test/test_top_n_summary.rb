# frozen_string_literal: true

require_relative 'test_helper'

class TestTopNSummary < Minitest::Test

  SummaryItem = Struct.new(:group, :memsize)

  class SummaryHash < Hash
    include MemoryProfiler::TopN
  end

  def stat_hash(entries)
    hash = SummaryHash.new
    entries.each_with_index do |(group, memsize), index|
      hash[index] = SummaryItem.new(group, memsize)
    end
    hash
  end

  # Builds a hash where each [group, count] entry expands to +count+ objects
  # of memsize 1, modelling the "A=12" style object counts.
  def counted_hash(entries)
    hash = SummaryHash.new
    entries.each do |group, count|
      count.times { |i| hash[hash.size] = SummaryItem.new(group, 1) }
    end
    hash
  end

  def test_grouped_stats
    hash = stat_hash([['A', 5], ['A', 7], ['B', 3]])

    assert_equal({ 'A' => [12, 2], 'B' => [3, 1] }, hash.grouped_stats(:group))
  end

  # worker 1 previews A=12 (hiding C=10), worker 2 previews B=13 (hiding C=10).
  # Concatenating local top-1 lists would pick between A and B; the merged
  # global ranking must prove C=20 is first.
  def test_merge_reveals_globally_dominant_group
    worker1 = MemoryProfiler::TopNSummary.collect('w1', counted_hash([['A', 12], ['C', 10]]), :group)
    worker2 = MemoryProfiler::TopNSummary.collect('w2', counted_hash([['B', 13], ['C', 10]]), :group)

    merged = MemoryProfiler::TopNSummary.merge([worker1, worker2], 1)

    assert merged.complete?
    assert_equal([{ data: 'C', count: 20 }], merged.objects)
    assert_equal([{ data: 'C', count: 20 }], merged.memory)
  end

  def test_merge_matches_local_top_n_ranking
    hash = stat_hash([['A', 12], ['C', 10], ['B', 13], ['C', 10]])
    expected_memory, expected_objects = hash.top_n(2, :group)

    worker1 = MemoryProfiler::TopNSummary.collect('w1', stat_hash([['A', 12], ['C', 10]]), :group)
    worker2 = MemoryProfiler::TopNSummary.collect('w2', stat_hash([['B', 13], ['C', 10]]), :group)
    merged = MemoryProfiler::TopNSummary.merge([worker1, worker2], 2)

    assert_equal(expected_memory, merged.memory)
    assert_equal(expected_objects, merged.objects)
    assert_equal([expected_memory, expected_objects], merged.to_a)
  end

  def test_truncated_summary_marks_result_incomplete
    worker1 = MemoryProfiler::TopNSummary.collect('w1', counted_hash([['A', 12], ['C', 10]]), :group, max: 1)
    worker2 = MemoryProfiler::TopNSummary.collect('w2', counted_hash([['B', 13], ['C', 10]]), :group, max: 1)

    refute worker1.complete?
    assert_equal({ 'A' => [12, 12] }, worker1.stats)

    merged = MemoryProfiler::TopNSummary.merge([worker1, worker2], 1)

    refute merged.complete?
    assert_equal([{ data: 'B', count: 13 }], merged.objects)
  end

  def test_duplicate_sample_is_counted_once
    worker1 = MemoryProfiler::TopNSummary.collect('w1', counted_hash([['A', 12], ['C', 10]]), :group)
    worker2 = MemoryProfiler::TopNSummary.collect('w2', counted_hash([['B', 13], ['C', 10]]), :group)

    merged = MemoryProfiler::TopNSummary.merge([worker1, worker2, worker1], 3)

    assert merged.complete?
    assert_equal([{ data: 'C', count: 20 }, { data: 'B', count: 13 }, { data: 'A', count: 12 }], merged.objects)
  end

  def test_memory_and_objects_keep_independent_tie_breaking
    # X and Y tie on memory (100 each); X wins objects 2-to-1.
    worker1 = MemoryProfiler::TopNSummary.collect('w1', stat_hash([['X', 50], ['X', 50]]), :group)
    worker2 = MemoryProfiler::TopNSummary.collect('w2', stat_hash([['Y', 100]]), :group)

    merged = MemoryProfiler::TopNSummary.merge([worker1, worker2], 2)

    assert_equal([{ data: 'X', count: 100 }, { data: 'Y', count: 100 }], merged.memory)
    assert_equal([{ data: 'X', count: 2 }, { data: 'Y', count: 1 }], merged.objects)
  end

  def test_merge_rejects_mixed_metric_methods
    by_group = MemoryProfiler::TopNSummary.collect('w1', stat_hash([['A', 1]]), :group)
    by_other = MemoryProfiler::TopNSummary.collect('w2', stat_hash([['A', 1]]), :memsize)

    assert_raises(ArgumentError) do
      MemoryProfiler::TopNSummary.merge([by_group, by_other], 1)
    end
  end

end
