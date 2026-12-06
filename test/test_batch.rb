# frozen_string_literal: true

require 'maxmind/db'
require 'minitest/autorun'

class BatchReaderTest < Minitest::Test
  class CountingDB < MaxMind::DB
    attr_accessor :node_reads

    def initialize(database, options = {})
      @node_reads = 0
      super
    end

    private

    def read_node(node_number, index)
      self.node_reads += 1
      super
    end
  end

  def test_batch_preserves_order_and_reuses_shared_paths
    reader = batch_reader

    reader.node_reads = 0
    values = reader.get_many_with_prefix_length(
      %w[0.0.0.0 32.0.0.0 64.0.0.0 0.0.0.0],
    )

    assert_equal(
      [
        ['north', 2],
        ['north', 2],
        ['south', 3],
        ['north', 2],
      ],
      values,
    )
    assert_equal(4, reader.node_reads)
    assert_equal('north', reader.get('0.0.0.0'))
    assert_equal(values, reader.get_many(%w[0.0.0.0 32.0.0.0 64.0.0.0 0.0.0.0]))
  end

  def test_batch_miss_does_not_inherit_a_neighbor_record
    reader = batch_reader

    assert_equal(
      [
        ['north', 2],
        [nil, 2],
        ['north', 2],
      ],
      reader.get_many_with_prefix_length(%w[0.0.0.0 128.0.0.0 0.0.0.0]),
    )
  end

  def test_batch_mixed_ip_versions_use_each_family_prefix_units
    reader = mixed_reader

    assert_equal(
      [
        ['v4', 1],
        ['v6', 1],
        ['v4', 1],
        [nil, 1],
        ['v6', 1],
      ],
      reader.get_many_with_prefix_length(
        ['0.0.0.0', '8000::', '0.0.0.0', '128.0.0.0', '8000::1'],
      ),
    )
  end

  def test_batch_data_failure_names_every_affected_request
    reader = broken_data_reader

    error = assert_raises(MaxMind::DB::BatchLookupError) do
      reader.get_many_with_prefix_length(
        %w[0.0.0.0 128.0.0.0 192.0.0.0 0.0.0.0],
      )
    end

    assert_equal([1, 2], error.indices)
    assert_equal(1, error.index)
    assert_equal(['128.0.0.0', '192.0.0.0'], error.ip_addresses)
    assert_includes(error.message, 'index 1 (128.0.0.0)')
    assert_includes(error.message, 'index 2 (192.0.0.0)')
  end

  def test_batch_address_failure_names_the_original_request
    reader = batch_reader

    error = assert_raises(MaxMind::DB::BatchAddressError) do
      reader.get_many_with_prefix_length(['0.0.0.0', '2001::'])
    end

    assert_equal(1, error.index)
    assert_equal('2001::', error.ip_address)
    assert_includes(error.message, 'batch request index 1')
  end

  private

  def batch_reader
    nodes = ''.b
    nodes << uint32(1) << uint32(2)
    nodes << uint32(20) << uint32(3)
    nodes << uint32(4) << uint32(4)
    nodes << uint32(26) << uint32(4)

    make_reader(nodes, 4, 4, "\x45north\x45south")
  end

  def mixed_reader
    nodes = ''.b
    96.times do |node_number|
      left = node_number == 95 ? 96 : node_number + 1
      right = node_number == 0 ? 113 : 97
      nodes << uint32(left) << uint32(right)
    end
    nodes << uint32(116) << uint32(97)

    make_reader(nodes, 97, 6, "\x42v6\x42v4")
  end

  def broken_data_reader
    nodes = uint32(17) << uint32(1017)

    make_reader(nodes, 1, 4, "\x45north")
  end

  def make_reader(nodes, node_count, ip_version, data)
    buffer = nodes + ("\x00".b * 16) + data
    buffer << "\xAB\xCD\xEFMaxMind.com".b
    buffer << metadata(node_count, ip_version)
    CountingDB.new(buffer, mode: MaxMind::DB::MODE_PARAM_IS_BUFFER)
  end

  def metadata(node_count, ip_version)
    "\xE3".b +
      "\x4Anode_count\xA1".b + node_count.chr.b +
      "\x4Brecord_size\xA1\x20".b +
      "\x4Aip_version\xA1".b + ip_version.chr.b
  end

  def uint32(value)
    [value].pack('N')
  end
end
