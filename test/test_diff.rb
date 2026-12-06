# frozen_string_literal: true

require 'maxmind/db'
require 'minitest/autorun'

class DiffTest < Minitest::Test
  class Node
    attr_accessor :id, :left, :right

    def initialize
      @left = nil
      @right = nil
    end

    def children
      [@left, @right]
    end

    def [](index)
      children[index]
    end

    def []=(index, value)
      if index.zero?
        @left = value
      else
        @right = value
      end
    end
  end

  class TreeBuilder
    METADATA_MARKER = "\xAB\xCD\xEFMaxMind.com".b

    def initialize(entries, ip_version:, record_size: 32)
      @ip_version = ip_version
      @record_size = record_size
      @root = Node.new
      entries.each do |(prefix, length, value)|
        insert(prefix, length, value)
      end
    end

    def build
      @nodes = []
      assign_ids(@root)
      @node_count = @nodes.length
      @data = ''.b
      @data_offsets = {}
      pointers = build_nodes
      buf = pointers
      buf << ("\x00".b * 16)
      buf << @data
      buf << METADATA_MARKER
      buf << metadata
      buf
    end

    private

    def insert(prefix, length, value)
      if length.zero?
        raise 'root records are not used by this test helper'
      end

      node = @root
      length.times do |depth|
        bit = (prefix >> (@ip_version == 6 ? 127 - depth : 31 - depth)) & 1
        child = node[bit]
        if depth == length - 1
          raise "overlapping prefix #{prefix}/#{length}" if child.is_a?(Node)

          node[bit] = value
        else
          child ||= Node.new
          raise "prefix inside a record #{prefix}/#{length}" unless child.is_a?(Node)

          node[bit] = child
          node = child
        end
      end
    end

    def assign_ids(node)
      node.id = @nodes.length
      @nodes << node
      node.children.each do |child|
        assign_ids(child) if child.is_a?(Node)
      end
    end

    def build_nodes
      buf = ''.b
      @nodes.each do |node|
        node.children.each do |child|
          buf << pack_uint32(child_pointer(child))
        end
      end
      buf
    end

    def child_pointer(child)
      case child
      when Node
        child.id
      when nil
        @node_count
      else
        @node_count + 16 + data_offset(child)
      end
    end

    def data_offset(value)
      return @data_offsets[value] if @data_offsets.key?(value)

      offset = @data.length
      @data_offsets[value] = offset
      encoded = encode_string(value.to_s)
      @data << encoded
      offset
    end

    def encode_string(value)
      raise 'test data string is too long' if value.length > 28

      (value.length + 0x40).chr.b + value.b
    end

    def pack_uint32(value)
      [value].pack('N')
    end

    def metadata
      map = "\xE9".b
      map << "\x4Anode_count".b << encode_uint16(@node_count)
      map << "\x4Brecord_size".b << encode_uint16(@record_size)
      map << "\x4Aip_version".b << encode_uint16(@ip_version)
      map << "\x4Ddatabase_type".b << "\x44test".b
      map << "\x49languages".b << "\x01\x04\x42en".b
      map << "\x5Bbinary_format_major_version".b << encode_uint16(2)
      map << "\x5Bbinary_format_minor_version".b << "\xA0".b
      map << "\x4Bbuild_epoch".b << "\xC0".b
      map << "\x4Bdescription".b << "\x42hi".b
      map
    end

    def encode_uint16(value)
      if value > 0xFF
        "\xA2".b + [value].pack('n')
      else
        "\xA1".b + value.chr.b
      end
    end
  end

  def reader(entries, ip_version: 4)
    buffer = TreeBuilder.new(entries, ip_version: ip_version).build
    MaxMind::DB.new(buffer, mode: MaxMind::DB::MODE_PARAM_IS_BUFFER)
  end

  def prefix(prefix_string)
    ip = IPAddr.new(prefix_string)
    length = prefix_string.split('/').fetch(1).to_i
    [ip.to_i, length, nil]
  end

  def v4(prefix_string, value)
    bits, length, = prefix(prefix_string)
    [bits, length, value]
  end

  def v6_ipv4(prefix_string, value)
    bits, length, = prefix(prefix_string)
    [bits, 96 + length, value]
  end

  def old_tree
    reader([v4('0.0.0.0/1', 'north')])
  end

  def new_tree
    reader([
             v4('0.0.0.0/2', 'north'),
             v4('64.0.0.0/3', 'central'),
             v4('96.0.0.0/3', 'north'),
           ])
  end

  def compare(old_reader, new_reader, **options)
    old_reader.diff(new_reader, **options).to_a
  end

  def test_separates_data_and_structure_changes
    rows = compare(old_tree, new_tree)

    assert_equal(%w[0.0.0.0 64.0.0.0 96.0.0.0], rows.map(&:start))
    assert_equal(
      [
        ['north', 'north', :structure, 1, 2],
        ['north', 'central', :data, 1, 3],
        ['north', 'north', :structure, 1, 3],
      ],
      rows.map do |row|
        [row.old_record, row.new_record, row.status,
         row.old_prefix_length, row.new_prefix_length]
      end,
    )

    assert_equal(['64.0.0.0'], rows.select(&:data_changed?).map(&:start))
    assert_equal(%w[0.0.0.0 96.0.0.0],
                 rows.select(&:structure_changed?).map(&:start))
    assert_equal('0.0.0.0/2', rows[0].network)
    assert_equal('64.0.0.0/3', rows[1].network)
    assert_equal('0.0.0.0/1', rows[1].old_network)
    assert_equal('64.0.0.0/3', rows[1].new_network)
  end

  def test_repartition_without_data_change_is_structure_only
    old_reader = reader([v4('0.0.0.0/1', 'north')])
    new_reader = reader([
                          v4('0.0.0.0/2', 'north'),
                          v4('64.0.0.0/2', 'north'),
                        ])

    rows = compare(old_reader, new_reader)

    assert_equal(%w[0.0.0.0 64.0.0.0], rows.map(&:start))
    assert(rows.all?(&:structure_changed?))
    refute(rows.any?(&:data_changed?))
  end

  def test_unassigned_is_distinct_from_one_side_having_data
    empty_reader = reader([])
    assigned_reader = reader([v4('64.0.0.0/3', 'central')])

    rows = compare(empty_reader, assigned_reader)
    changed = rows.find { |row| row.start == '64.0.0.0' }

    refute_nil(changed)
    assert_nil(changed.old_record)
    assert_equal('central', changed.new_record)
    assert(changed.data_changed?)
  end

  def test_both_unassigned_can_be_kept_if_requested
    first = reader([])
    second = reader([])

    rows = compare(first, second, include_unassigned: true, include_unchanged: true)

    refute_empty(rows)
    assert(rows.all?(&:both_unassigned?))
    assert_equal([nil, nil], rows.first.to_a.drop(1))
  end

  def test_cursor_resumes_after_a_difference_range
    old_reader = old_tree
    new_reader = new_tree
    diff = old_reader.diff(new_reader)
    first_round = []
    diff.each do |segment|
      first_round << segment
      break if first_round.length == 2
    end

    cursor = diff.cursor
    assert_equal('96.0.0.0', cursor.next_address)
    assert_equal(
      '0.0.0.0',
      MaxMind::DB::Diff.address_string_for_bits(cursor.old_position[:start], 32),
    )
    second_round = old_reader.diff(new_reader, cursor: cursor).to_a
    all_rows = compare(old_reader, new_reader)

    assert_equal(all_rows, first_round + second_round)
  end

  def test_cursor_can_be_a_plain_next_address
    old_reader = old_tree
    new_reader = new_tree

    rows = old_reader.diff(new_reader, cursor: '96.0.0.0').to_a
    assert_equal(['96.0.0.0'], rows.map(&:start))
  end

  def test_cursor_is_bound_to_the_two_versions
    diff = old_tree.diff(new_tree)
    diff.first(2)
    cursor = diff.cursor
    other = reader([v4('0.0.0.0/1', 'different')])

    error = assert_raises(MaxMind::DB::Diff::VersionMismatchError) do
      old_tree.diff(other, cursor: cursor).to_a
    end
    assert_match(/right database version/, error.message)
  end

  def test_ipv4_subtree_uses_visible_results_not_physical_node_ids
    old_reader = reader([
                          v6_ipv4('0.0.0.0/1', 'north'),
                        ], ip_version: 6)
    new_reader = reader([
                          v6_ipv4('0.0.0.0/2', 'north'),
                          v6_ipv4('64.0.0.0/2', 'north'),
                        ], ip_version: 6)

    rows = old_reader.diff(new_reader, family: 4).to_a
    assert_equal(%w[0.0.0.0 64.0.0.0], rows.map(&:start))
    assert(rows.all?(&:structure_changed?))
    refute(rows.any?(&:data_changed?))

    assert_equal('north', old_reader.get('64.0.0.0'))
    assert_equal('north', old_reader.get(IPAddr.new('64.0.0.0')))
    assert_equal(1, old_reader.get_with_prefix_length('64.0.0.0').last)
  end

  def test_point_lookups_and_address_forms_are_unchanged
    old_reader = old_tree
    new_reader = new_tree

    assert_equal('north', old_reader.get('32.0.0.0'))
    assert_equal('north', old_reader.get(IPAddr.new('32.0.0.0')))
    assert_equal('central', new_reader.get('64.0.0.0'))
    assert_equal('central', new_reader.get(IPAddr.new('64.0.0.0')))
    assert_equal(3, new_reader.get_with_prefix_length('64.0.0.0').last)
  end
end
