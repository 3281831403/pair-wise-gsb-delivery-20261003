# frozen_string_literal: true

require_relative 'test_helper'

class TestSnapshotView < Minitest::Test
  # Build a StatHash whose Stats are uniquely identifiable by generation.
  def build_stats(generation, count)
    stats = MemoryProfiler::StatHash.new
    count.times do |i|
      stats[i] = MemoryProfiler::Stat.new(
        "Class#{generation}",            # class_name
        "gem-#{generation}",             # gem
        "file-#{generation}.rb",         # file
        "file-#{generation}.rb:#{i}",    # location
        (i + 1) * 10,                    # memsize
        +"string-#{generation}-#{i}"     # string_value
      )
    end
    stats
  end

  def publish(results, generation, count, retained: 0)
    results.register_results(
      build_stats(generation, count),
      build_stats(generation, retained),
      50
    )
  end

  def dimension_data(rows)
    rows.map { |row| row[:data] }
  end

  def test_register_results_republishes_all_dimensions_atomically
    results = MemoryProfiler::Results.new

    publish(results, :A, 3)
    view_a = results.view
    view_a.allocated_objects_by_class

    publish(results, :B, 4)
    view_b = results.view

    # The publisher and the freshly opened page two all observe generation B.
    assert_equal(['ClassB'], dimension_data(results.allocated_objects_by_class))
    assert_equal(['file-B.rb'], dimension_data(view_b.allocated_memory_by_file))
    assert_equal(4, view_b.strings_allocated.size)
    assert_equal(4, view_b.total_allocated)
    assert_equal(100, view_b.total_allocated_memsize)

    # The already open page one keeps observing generation A on the views it
    # had, including dimensions it only opens after B was published.
    assert_equal(['ClassA'], dimension_data(view_a.allocated_objects_by_class))
    assert_equal(['file-A.rb'], dimension_data(view_a.allocated_memory_by_file))
    assert_equal(3, view_a.strings_allocated.size)
    assert_equal(3, view_a.total_allocated)
    assert_equal(60, view_a.total_allocated_memsize)
  end

  def test_view_pins_one_consistent_snapshot_across_dimensions
    results = MemoryProfiler::Results.new
    publish(results, :A, 2, retained: 1)
    view_a = results.view

    publish(results, :B, 5, retained: 2)

    %i[
      allocated_objects_by_class
      allocated_memory_by_file
      allocated_objects_by_gem
      retained_objects_by_location
    ].each do |dimension|
      refute_equal(results.public_send(dimension), view_a.public_send(dimension))
    end

    assert_equal(['file-A.rb'], dimension_data(view_a.allocated_memory_by_file))
    assert_equal(2, view_a.total_allocated)
    assert_equal(1, view_a.total_retained)
  end

  def test_dimensions_are_memoized_per_snapshot_and_not_copied_per_page
    results = MemoryProfiler::Results.new
    publish(results, :A, 2)
    view_a = results.view

    # Repeated reads of the same lazy dimension stay consistent even though
    # each read hands back an independent, caller-owned copy.
    first = view_a.allocated_memory_by_file
    second = view_a.allocated_memory_by_file
    refute_same(first, second)
    assert_equal(first, second)

    # The raw Stat tables live once on the snapshot and are shared by every
    # dimension instead of being duplicated for each page.
    assert_same(results.view.allocated, view_a.allocated)
    assert_same(results.view.retained, view_a.retained)
  end

  def test_returned_data_is_isolated_from_cached_observations
    results = MemoryProfiler::Results.new
    publish(results, :B, 3)
    view = results.view

    dimension = view.allocated_objects_by_class
    dimension.clear
    dimension << { data: 'Tampered', count: 999 }
    assert_equal(['ClassB'], dimension_data(view.allocated_objects_by_class))

    strings = view.strings_allocated
    strings.clear
    assert_equal(3, view.strings_allocated.size)

    headline = view.strings_allocated[0][0]
    headline << '-mutated'
    refute_includes(view.strings_allocated[0][0], '-mutated')
  end

  def test_pretty_print_works_on_a_pinned_view
    results = MemoryProfiler::Results.new
    publish(results, :A, 2)
    view = results.view
    publish(results, :B, 3)

    io = StringIO.new
    view.pretty_print(io, detailed_report: false)
    assert_match(/Total allocated: 30 bytes \(2 objects\)/, io.string)
    refute_match(/file-B\.rb/, io.string)
  end

  def test_empty_results_still_pretty_print
    io = StringIO.new
    assert_silent { MemoryProfiler::Results.new.pretty_print(io) }
    assert_match(/^Total allocated: 0 bytes \(0 objects\)/, io.string)
  end

  def test_register_results_returns_self
    results = MemoryProfiler::Results.new
    returned = publish(results, :A, 1)
    assert_same(results, returned)
  end

  def test_unreferenced_snapshot_is_reclaimed_with_its_caches
    weak_ref = ObjectSpace::WeakMap.new
    results = MemoryProfiler::Results.new
    publish(results, :A, 4)
    view = results.view
    view.allocated_objects_by_class
    view.strings_allocated
    weak_ref[:snapshot] = view

    publish(results, :B, 5)
    view = nil
    6.times { GC.start }

    assert_nil(weak_ref[:snapshot], 'a snapshot with no remaining views should be garbage collected')
    assert_equal(5, results.view.total_allocated)
  end

  def test_open_view_keeps_its_snapshot_alive
    weak_ref = ObjectSpace::WeakMap.new
    results = MemoryProfiler::Results.new
    publish(results, :A, 4)
    view = results.view
    view.allocated_objects_by_class
    weak_ref[:snapshot] = view

    publish(results, :B, 5)
    6.times { GC.start }

    refute_nil(weak_ref[:snapshot], 'an open view must keep its generation reachable')
    assert_equal(4, view.total_allocated)
  end

  def test_custom_registered_type_follows_generation_pinning
    MemoryProfiler::Results.register_type('widget', :gem)

    results = MemoryProfiler::Results.new
    publish(results, :A, 2)
    view_a = results.view
    publish(results, :B, 3)

    assert_equal(['gem-A'], dimension_data(view_a.allocated_objects_by_widget))
    assert_equal(['gem-B'], dimension_data(results.allocated_objects_by_widget))
    assert_equal(['gem-A'], dimension_data(view_a.allocated_memory_by_widget))
  ensure
    MemoryProfiler::Results::LOOKUPS.delete('widget')
  end
end
