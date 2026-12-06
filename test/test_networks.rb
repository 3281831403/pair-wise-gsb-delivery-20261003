# frozen_string_literal: true

require 'maxmind/db'
require 'minitest/autorun'

class NetworksTest < Minitest::Test
  # The tests build databases in memory so they do not depend on the
  # test-data submodule. Only record_size 24 trees are needed.

  # A small IPv4 tree covering 0.0.0.0/0:
  #
  #   0.0.0.0/2    -> 'A'
  #   64.0.0.0/3   -> 'B'
  #   96.0.0.0/3   -> empty
  #   128.0.0.0/1  -> empty
  #
  # The upper half of the space is split into two uneven data networks and
  # the lower half has no allocations.
  def small_tree_reader(build_epoch: 42)
    node_count = 3
    record_a = node_count + 16     # 'A' is at data section offset 0
    record_b = node_count + 16 + 2 # 'B' is at offset 2 ("\x41A" is 2 bytes)
    empty = node_count

    make_db(
      [
        [1, empty],       # 0.0.0.0/1 -> node 1, 128.0.0.0/1 -> empty
        [record_a, 2],    # 0.0.0.0/2 -> 'A',   64.0.0.0/2 -> node 2
        [record_b, empty] # 64.0.0.0/3 -> 'B',  96.0.0.0/3 -> empty
      ],
      %w[A B],
      build_epoch: build_epoch,
    )
  end

  def make_db(nodes, records, ip_version: 4, build_epoch: 42)
    tree = nodes.map do |left, right|
      [left].pack('N').byteslice(1, 3) + [right].pack('N').byteslice(1, 3)
    end.join
    data = records.map { |record| (0x40 | record.bytesize).chr.b + record.b }.join
    buf = tree +
          ("\x00".b * 16) +
          data +
          "\xab\xcd\xefMaxMind.com".b +
          metadata_map(nodes.length, ip_version, build_epoch)

    MaxMind::DB.new(buf, mode: MaxMind::DB::MODE_PARAM_IS_BUFFER)
  end

  def metadata_map(node_count, ip_version, build_epoch)
    "\xe9".b +
      "\x4anode_count\xc4".b + [node_count].pack('N') +
      "\x4brecord_size\xa1\x18".b + # 24
      "\x4aip_version\xa1".b + ip_version.chr.b +
      "\x4ddatabase_type\x44test".b +
      "\x49languages\x01\x04\x42en".b +
      "\x5bbinary_format_major_version\xa1\x02".b +
      "\x5bbinary_format_minor_version\xa0".b +
      "\x4bbuild_epoch\xc4".b + [build_epoch].pack('N') +
      "\x4bdescription\x42hi".b
  end

  def summarize(results)
    results.map { |result| [result.network.to_s, result.prefix_length, result.record] }
  end

  def test_whole_space_with_empty
    reader = small_tree_reader
    results = reader.networks_within(nil, include_empty: true).to_a

    assert_equal(
      [
        ['0.0.0.0', 2, 'A'],
        ['64.0.0.0', 3, 'B'],
        ['96.0.0.0', 3, nil],
        ['128.0.0.0', 1, nil],
      ],
      summarize(results),
    )

    assert_equal('64.0.0.0', results[1].first.to_s)
    assert_equal('95.255.255.255', results[1].last.to_s)
    assert_equal('96.0.0.0', results[2].first.to_s)
    assert_equal('127.255.255.255', results[2].last.to_s)
    refute(results[0].empty?)
    assert(results[2].empty?)
    assert(results[3].empty?)
    reader.close
  end

  def test_empty_networks_are_skipped_by_default
    reader = small_tree_reader

    assert_equal(
      [
        ['0.0.0.0', 2, 'A'],
        ['64.0.0.0', 3, 'B'],
      ],
      summarize(reader.networks_within.to_a),
    )
    reader.close
  end

  def test_results_are_clipped_to_the_requested_range
    reader = small_tree_reader

    # The requested range ends at the boundary between the two halves, so
    # the empty lower half is not reported.
    assert_equal(
      [
        ['0.0.0.0', 2, 'A'],
        ['64.0.0.0', 3, 'B'],
        ['96.0.0.0', 3, nil],
      ],
      summarize(reader.networks_within('0.0.0.0/1', include_empty: true).to_a),
    )

    # The database network 0.0.0.0/2 extends beyond the requested range;
    # only the intersecting part comes back.
    results = reader.networks_within('32.0.0.0/3').to_a

    assert_equal([['32.0.0.0', 3, 'A']], summarize(results))
    assert_equal('32.0.0.0', results[0].first.to_s)
    assert_equal('63.255.255.255', results[0].last.to_s)

    assert_equal(
      [
        ['64.0.0.0', 3, 'B'],
        ['96.0.0.0', 3, nil],
      ],
      summarize(reader.networks_within('64.0.0.0/2', include_empty: true).to_a),
    )
    reader.close
  end

  def test_range_on_existing_prefix_boundaries_adds_no_networks
    reader = small_tree_reader

    assert_equal(
      [['0.0.0.0', 2, 'A']],
      summarize(reader.networks_within('0.0.0.0/2', include_empty: true).to_a),
    )
    assert_equal(
      [['64.0.0.0', 3, 'B']],
      summarize(reader.networks_within('64.0.0.0/3', include_empty: true).to_a),
    )
    assert_equal(
      [['128.0.0.0', 1, nil]],
      summarize(reader.networks_within('128.0.0.0/1', include_empty: true).to_a),
    )
    reader.close
  end

  def test_single_address_range
    reader = small_tree_reader

    assert_equal(
      [['70.0.0.1', 32, 'B']],
      summarize(reader.networks_within('70.0.0.1').to_a),
    )
    assert_equal(
      [['70.0.0.1', 32, 'B']],
      summarize(reader.networks_within(IPAddr.new('70.0.0.1')).to_a),
    )
    reader.close
  end

  def test_checked_empty_range_vs_uncoverable_range
    reader = small_tree_reader

    # The range was checked and holds no records.
    assert_empty(reader.networks_within('128.0.0.0/1').to_a)
    assert_empty(reader.networks_within('200.0.0.0/8').to_a)

    # The database cannot cover the range at all.
    error = assert_raises(ArgumentError) do
      reader.networks_within('2001:db8::/32')
    end
    assert_match(/IPv6 range in an IPv4-only database/, error.message)
    reader.close
  end

  def test_boundary_walk_does_not_enumerate_addresses
    reader = small_tree_reader
    results = reader.networks_within(nil, include_empty: true).to_a

    # 2**32 addresses, four networks. The empty lower half is one result,
    # not 2**31 individual addresses.
    assert_equal(4, results.length)
    assert_equal(2**31, results[3].last.to_i - results[3].first.to_i + 1)
    reader.close
  end

  def test_resume_continues_in_order_after_each_result
    reader = small_tree_reader
    iterator = reader.networks_within(nil, include_empty: true)
    all = []
    bookmarks = []
    iterator.each do |result|
      all << result
      bookmarks << iterator.bookmark
      assert_equal(result.network, bookmarks.last.network)
    end

    bookmarks.each_with_index do |bookmark, index|
      resumed = reader.networks_within(nil, include_empty: true, resume: bookmark).to_a

      assert_equal(
        summarize(all[(index + 1)..]),
        summarize(resumed),
        "resuming after result #{index}",
      )
    end
    reader.close
  end

  def test_bookmark_is_nil_before_any_result
    reader = small_tree_reader

    assert_nil(reader.networks_within.bookmark)
    reader.close
  end

  def test_resume_rejects_a_different_data_version
    reader = small_tree_reader(build_epoch: 42)
    other = small_tree_reader(build_epoch: 43)
    iterator = reader.networks_within
    iterator.each { break }
    bookmark = iterator.bookmark

    error = assert_raises(ArgumentError) do
      other.networks_within(nil, resume: bookmark)
    end
    assert_match(/cannot be resumed from a different data version/, error.message)
    reader.close
    other.close
  end

  def test_resume_rejects_a_different_range
    reader = small_tree_reader
    iterator = reader.networks_within
    iterator.each { break }
    bookmark = iterator.bookmark

    error = assert_raises(ArgumentError) do
      reader.networks_within('0.0.0.0/1', resume: bookmark)
    end
    assert_match(/different range/, error.message)
    reader.close
  end

  def test_resume_rejects_non_bookmark
    reader = small_tree_reader

    assert_raises(ArgumentError) do
      reader.networks_within(nil, resume: '0.0.0.0/2')
    end
    reader.close
  end

  def test_ipv6_database
    node_count = 1
    record_a = node_count + 16
    empty = node_count
    reader = make_db([[record_a, empty]], ['A'], ip_version: 6)

    assert_equal(
      [
        ['::', 1, 'A'],
        ['8000::', 1, nil],
      ],
      summarize(reader.networks_within(nil, include_empty: true).to_a),
    )
    assert_equal(
      [['::', 1, 'A']],
      summarize(reader.networks_within('::/1').to_a),
    )
    reader.close
  end

  def test_ipv4_range_in_ipv6_database
    node_count = 1
    record_a = node_count + 16
    empty = node_count
    reader = make_db([[record_a, empty]], ['A'], ip_version: 6)

    assert_equal(
      [['1.0.0.0', 8, 'A']],
      summarize(reader.networks_within('1.0.0.0/8').to_a),
    )
    reader.close
  end

  def test_point_lookup_still_works
    reader = small_tree_reader

    assert_equal('A', reader.get('1.2.3.4'))
    assert_equal('B', reader.get('70.0.0.1'))
    assert_nil(reader.get('200.0.0.1'))
    assert_equal(['B', 3], reader.get_with_prefix_length('70.0.0.1'))
    reader.close
  end

  def test_each_returns_an_enumerator_without_a_block
    reader = small_tree_reader

    assert_equal(
      %w[A B],
      reader.networks_within('0.0.0.0/1').map(&:record),
    )
    reader.close
  end
end
