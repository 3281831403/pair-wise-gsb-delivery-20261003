# frozen_string_literal: true

require_relative 'test_helper'

class TestStringAggregator < Minitest::Test

  # Build a StatHash-like enumerable of Stat objects, one per entry.
  # entries is an array of [string, location] pairs.
  def build_stats(entries)
    hash = MemoryProfiler::StatHash.new.compare_by_identity
    entries.each do |string, location|
      stat = MemoryProfiler::Stat.new('String', 'other', location, location, 40, string)
      hash[stat.object_id] = stat
    end
    hash
  end

  def utf8_code
    @utf8_code ||= +"code"
  end

  def binary_code
    @binary_code ||= "code".dup.force_encoding(Encoding::ASCII_8BIT)
  end

  def test_interleaved_revisions_are_published_as_atomic_samples
    aggregator = MemoryProfiler::StringAggregator.new(top: 50)

    # Process A, sample 7, revision 1:
    #   "code" (UTF-8) allocated twice at location a, retained once at a.
    a_allocated_v1 = build_stats([[utf8_code, "a"], [utf8_code, "a"]])
    a_retained_v1 = build_stats([[utf8_code, "a"]])

    # Process B, sample 7, revision 1:
    #   UTF-8 "code" once at b, and a byte-identical ASCII-8BIT once at d.
    b_allocated = build_stats([[utf8_code, "b"], [binary_code, "d"]])
    b_retained = build_stats([])

    # Process A, revision 2 moves its activity to location c.
    a_allocated_v2 = build_stats([[utf8_code, "c"], [utf8_code, "c"]])
    a_retained_v2 = build_stats([[utf8_code, "c"]])

    # A revision 1 lands completely first. The first half is buffered, the
    # second one publishes the whole revision atomically.
    refute aggregator.receive(process: "A", sample: 7, revision: 1,
                              type: "allocated", stats: a_allocated_v1)
    assert aggregator.receive(process: "A", sample: 7, revision: 1,
                              type: "retained", stats: a_retained_v1)

    assert_equal 2, aggregator.allocated_count_for(utf8_code, "a")
    assert_equal 1, aggregator.retained_count_for(utf8_code, "a")

    # B revision 1 completes.
    refute aggregator.receive(process: "B", sample: 7, revision: 1,
                              type: "allocated", stats: b_allocated)
    assert aggregator.receive(process: "B", sample: 7, revision: 1,
                              type: "retained", stats: b_retained)

    assert_equal 1, aggregator.allocated_count_for(utf8_code, "b")
    assert_equal 1, aggregator.allocated_count_for(binary_code, "d")

    # The encodings distinguish the two strings even though the bytes match.
    assert_equal 0, aggregator.allocated_count_for(utf8_code, "d")
    assert_equal 0, aggregator.allocated_count_for(binary_code, "b")

    # A revision 2 retained half arrives first. Nothing changes yet: the reader
    # still sees revision 1.
    refute aggregator.receive(process: "A", sample: 7, revision: 2,
                              type: "retained", stats: a_retained_v2)
    assert_equal 2, aggregator.allocated_count_for(utf8_code, "a")
    assert_equal 1, aggregator.retained_count_for(utf8_code, "a")
    assert_equal 0, aggregator.retained_count_for(utf8_code, "c")

    # Retransmitting B while A revision 2 is half-open must not move any count.
    refute aggregator.receive(process: "B", sample: 7, revision: 1,
                              type: "allocated", stats: b_allocated)
    assert_equal 1, aggregator.allocated_count_for(utf8_code, "b")

    # Late redelivery of an A revision 1 half is likewise a no-op retry.
    refute aggregator.receive(process: "A", sample: 7, revision: 1,
                              type: "retained", stats: a_retained_v1)
    assert_equal 1, aggregator.retained_count_for(utf8_code, "a")

    # The second allocated half completes revision 2 atomically.
    assert aggregator.receive(process: "A", sample: 7, revision: 2,
                              type: "allocated", stats: a_allocated_v2)

    # Old contribution at a is gone in one step; c is A's new location.
    assert_equal 0, aggregator.allocated_count_for(utf8_code, "a")
    assert_equal 0, aggregator.retained_count_for(utf8_code, "a")
    assert_equal 2, aggregator.allocated_count_for(utf8_code, "c")
    assert_equal 1, aggregator.retained_count_for(utf8_code, "c")

    # B and the binary entry remain independently queryable.
    assert_equal 1, aggregator.allocated_count_for(utf8_code, "b")
    assert_equal 1, aggregator.allocated_count_for(binary_code, "d")
  end

  def test_retry_of_an_identical_half_is_allowed
    aggregator = MemoryProfiler::StringAggregator.new
    allocated = build_stats([[utf8_code, "a"], [utf8_code, "a"]])
    retained = build_stats([[utf8_code, "a"]])

    aggregator.receive(process: "A", sample: 1, type: "allocated", stats: allocated)
    aggregator.receive(process: "A", sample: 1, type: "retained", stats: retained)

    # Re-delivering either half after publication is an idempotent retry that
    # never publishes anything new.
    refute aggregator.receive(process: "A", sample: 1, type: "allocated", stats: allocated)
    refute aggregator.receive(process: "A", sample: 1, type: "retained", stats: retained)

    assert_equal 2, aggregator.allocated_count_for(utf8_code, "a")
    assert_equal 1, aggregator.retained_count_for(utf8_code, "a")
  end

  def test_conflicting_redelivery_keeps_the_confirmed_counts
    aggregator = MemoryProfiler::StringAggregator.new
    allocated = build_stats([[utf8_code, "a"], [utf8_code, "a"]])
    retained = build_stats([[utf8_code, "a"]])

    aggregator.receive(process: "A", sample: 1, type: "allocated", stats: allocated)
    aggregator.receive(process: "A", sample: 1, type: "retained", stats: retained)

    conflicting = build_stats([[utf8_code, "a"], [utf8_code, "z"]])

    error = assert_raises(MemoryProfiler::StringAggregator::ConflictingSampleError) do
      aggregator.receive(process: "A", sample: 1, type: "allocated", stats: conflicting)
    end
    assert_match(/process "A"/, error.message)
    assert_match(/sample 1/, error.message)

    # The originally confirmed allocation and retention counts still read back.
    assert_equal 2, aggregator.allocated_count_for(utf8_code, "a")
    assert_equal 1, aggregator.retained_count_for(utf8_code, "a")
    assert_equal 0, aggregator.allocated_count_for(utf8_code, "z")
  end

  def test_conflicting_pending_half_does_not_publish
    aggregator = MemoryProfiler::StringAggregator.new
    aggregator.receive(process: "A", sample: 3, revision: 2,
                       type: "allocated", stats: build_stats([[utf8_code, "a"]]))

    assert_raises(MemoryProfiler::StringAggregator::ConflictingSampleError) do
      aggregator.receive(process: "A", sample: 3, revision: 2,
                         type: "allocated", stats: build_stats([[utf8_code, "z"]]))
    end

    # The original buffered half survives; completing it publishes revision 2.
    aggregator.receive(process: "A", sample: 3, revision: 2,
                       type: "retained", stats: build_stats([[utf8_code, "a"]]))
    assert_equal 1, aggregator.allocated_count_for(utf8_code, "a")
  end

  def test_strings_are_identified_by_bytes_and_encoding_not_display_name
    aggregator = MemoryProfiler::StringAggregator.new

    long_utf8 = +("x" * 250)
    long_binary = +("x" * 250).force_encoding(Encoding::ASCII_8BIT)
    aggregator.receive(process: "A", sample: 1, type: "allocated",
                       stats: build_stats([[long_utf8, "a"], [long_binary, "b"]]))
    aggregator.receive(process: "A", sample: 1, type: "retained", stats: build_stats([]))

    # The display label is shortened but the full bytes keep the groups apart.
    report = aggregator.strings_allocated
    assert_equal 2, report.size
    assert(report.all? { |display, _locations| display.size == 200 })

    assert_equal 1, aggregator.allocated_count_for(long_utf8, "a")
    assert_equal 1, aggregator.allocated_count_for(long_binary, "b")
  end

  def test_unconvertible_bytes_are_diagnosable_but_do_not_change_identity
    aggregator = MemoryProfiler::StringAggregator.new

    # 0xFF is invalid as UTF-8 but perfectly valid as ASCII-8BIT.
    raw = "\xff".dup.force_encoding(Encoding::ASCII_8BIT)
    aggregator.receive(process: "A", sample: 1, type: "allocated",
                       stats: build_stats([[raw, "a"], [raw, "a"]]))
    aggregator.receive(process: "A", sample: 1, type: "retained",
                       stats: build_stats([[raw, "a"]]))

    display, locations = aggregator.strings_allocated.first
    assert_equal Encoding::ASCII_8BIT, display.encoding
    assert_equal [["a", 2]], locations
    assert_equal 2, aggregator.allocated_count_for(raw, "a")
    assert_equal 1, aggregator.retained_count_for(raw, "a")
  end

  def test_a_half_open_revision_never_changes_visible_counts
    aggregator = MemoryProfiler::StringAggregator.new
    aggregator.receive(process: "A", sample: 1, revision: 1,
                       type: "allocated", stats: build_stats([[utf8_code, "a"]]))
    aggregator.receive(process: "A", sample: 1, revision: 1,
                       type: "retained", stats: build_stats([[utf8_code, "a"]]))

    aggregator.receive(process: "A", sample: 1, revision: 2,
                       type: "allocated", stats: build_stats([[utf8_code, "c"]]))

    assert_equal 1, aggregator.allocated_count_for(utf8_code, "a")
    assert_equal 0, aggregator.allocated_count_for(utf8_code, "c")
    assert_equal 1, aggregator.samples[["A", 1]].published_revision
  end

  def test_a_lower_revision_arriving_late_never_downgrades_published_data
    aggregator = MemoryProfiler::StringAggregator.new
    aggregator.receive(process: "A", sample: 1, revision: 1,
                       type: "allocated", stats: build_stats([[utf8_code, "a"]]))
    aggregator.receive(process: "A", sample: 1, revision: 1,
                       type: "retained", stats: build_stats([[utf8_code, "a"]]))
    aggregator.receive(process: "A", sample: 1, revision: 2,
                       type: "allocated", stats: build_stats([[utf8_code, "c"]]))
    aggregator.receive(process: "A", sample: 1, revision: 2,
                       type: "retained", stats: build_stats([[utf8_code, "c"]]))

    # A stale revision 1 redelivery (both halves) must not retract revision 2.
    refute aggregator.receive(process: "A", sample: 1, revision: 1,
                              type: "allocated", stats: build_stats([[utf8_code, "a"]]))
    refute aggregator.receive(process: "A", sample: 1, revision: 1,
                              type: "retained", stats: build_stats([[utf8_code, "a"]]))

    assert_equal 0, aggregator.allocated_count_for(utf8_code, "a")
    assert_equal 1, aggregator.allocated_count_for(utf8_code, "c")
  end

  def test_original_stat_objects_are_not_retained
    aggregator = MemoryProfiler::StringAggregator.new
    stats = build_stats([[utf8_code, "a"]])
    stat = stats.each_value.first

    aggregator.receive(process: "A", sample: 1, type: "allocated", stats: stats)
    aggregator.receive(process: "A", sample: 1, type: "retained", stats: build_stats([]))

    stored = aggregator.samples[["A", 1]].chunks.values
    refute(stored.any? { |chunk| contains_stat?(chunk, stat) },
           "the aggregator must not retain the original Stat objects")
    assert_equal 1, aggregator.allocated_count_for(utf8_code, "a")
  end

  def contains_stat?(object, stat)
    case object
    when MemoryProfiler::Stat then object.equal?(stat)
    when Hash then object.keys.any? { |key| contains_stat?(key, stat) } ||
                   object.values.any? { |value| contains_stat?(value, stat) }
    when Array then object.any? { |element| contains_stat?(element, stat) }
    else false
    end
  end

  def test_report_shape_matches_results_string_report
    aggregator = MemoryProfiler::StringAggregator.new
    aggregator.receive(process: "A", sample: 1,
                       type: "allocated",
                       stats: build_stats([[utf8_code, "a"], [utf8_code, "a"], [utf8_code, "b"]]))
    aggregator.receive(process: "A", sample: 1, type: "retained", stats: build_stats([]))

    report = aggregator.strings_allocated
    assert_equal 1, report.size
    display, locations = report.first
    assert_equal "code", display
    assert_equal [["a", 2], ["b", 1]], locations
    assert_empty aggregator.strings_retained
  end

  def test_top_limits_the_report_groups
    aggregator = MemoryProfiler::StringAggregator.new(top: 1)
    stats = []
    stats << [+"one", "a"]
    2.times { stats << [+"two", "b"] }

    aggregator.receive(process: "A", sample: 1, type: "allocated", stats: build_stats(stats))
    aggregator.receive(process: "A", sample: 1, type: "retained", stats: build_stats([]))

    assert_equal 1, aggregator.strings_allocated.size
    assert_equal "two", aggregator.strings_allocated.first[0]
  end

  def test_unknown_type_is_rejected
    aggregator = MemoryProfiler::StringAggregator.new
    assert_raises(ArgumentError) do
      aggregator.receive(process: "A", sample: 1, type: "bogus", stats: [])
    end
  end
end
