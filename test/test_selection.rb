# frozen_string_literal: true

require 'maxmind/db'
require 'minitest/autorun'

class SelectionTest < Minitest::Test
  class CountingReader
    attr_reader :bytes_read, :reads

    def initialize(io)
      @io = io
      @bytes_read = 0
      @reads = []
    end

    def getbyte(offset)
      @bytes_read += 1
      @io.getbyte(offset)
    end

    def read(offset, size)
      @bytes_read += size
      @reads << [offset, size]
      @io.read(offset, size)
    end

    def size
      @io.size
    end
  end

  def encode_pointer(offset)
    [(1 << 5) | ((offset >> 8) & 0x7), offset & 0xff].pack('C*').b
  end

  def encode_map(entries)
    buffer = (0xe0 | entries.length).chr.b
    entries.each do |key, value|
      buffer << (0x40 | key.bytesize).chr.b
      buffer << key.b
      buffer << value
    end
    buffer
  end

  # The target string starts at offset 0. Both the root "wanted" field and
  # "nested"."wanted" reach it through a pointer.
  def record_and_offsets
    target = "\x43yes".b
    big_payload = 'x'.b * 23
    big_value = (0x80 | big_payload.bytesize).chr.b + big_payload
    pointer = encode_pointer(0)
    nested = encode_map([['wanted', pointer]])
    entries = [
      ['wanted', pointer],
      ['other', big_value],
      ['empty', "\x40".b],
      ['nested', nested],
    ]
    buffer = target + encode_map(entries)

    {
      buffer: buffer,
      root: target.bytesize,
      big_payload_offset: buffer.index(big_payload),
      big_payload_size: big_payload.bytesize,
    }
  end

  def test_selects_only_requested_fields
    fixture = record_and_offsets
    memory = MaxMind::DB::MemoryReader.new(fixture[:buffer], is_buffer: true)
    counting = CountingReader.new(memory)
    decoder = MaxMind::DB::Decoder.new(counting, 0)
    paths = [['wanted'], %w[nested wanted], ['empty'], ['absent']]

    result = decoder.decode_selected(fixture[:root], paths)

    assert_equal(
      {
        'wanted' => 'yes',
        'nested' => { 'wanted' => 'yes' },
        'empty' => '',
      },
      result
    )
    assert_equal(['yes', 'yes', '', nil], result.values)
    assert_equal(paths, result.entries.map(&:path))
    assert(result.found?(['wanted']))
    assert(result.missing?(['absent']))
    refute(result.key?('absent'))
    assert_equal('', result['empty'])

    big_start = fixture[:big_payload_offset]
    big_end = big_start + fixture[:big_payload_size]
    refute(
      counting.reads.any? { |offset, size| offset < big_end && offset + size > big_start },
      'an unselected bytes payload was read'
    )

    full, = decoder.decode(fixture[:root])
    expected = {
      'wanted' => full['wanted'],
      'nested' => { 'wanted' => full['nested']['wanted'] },
      'empty' => full['empty'],
    }
    assert_equal(expected, result)
  end

  def test_pointer_and_local_paths_record_the_shared_source
    fixture = record_and_offsets
    memory = MaxMind::DB::MemoryReader.new(fixture[:buffer], is_buffer: true)
    decoder = MaxMind::DB::Decoder.new(memory, 0)
    result = decoder.decode_selected(fixture[:root], [['wanted'], %w[nested wanted]])

    local = result.source(['wanted'])
    indirect = result.source(%w[nested wanted])

    assert_equal(0, local.value_offset)
    assert_equal(0, indirect.value_offset)
    assert(local.pointer_offset)
    assert(indirect.pointer_offset)
    assert_equal(0, local.pointer_target)
    assert_equal(0, indirect.pointer_target)
  end

  def test_boundary_is_reported_without_stopping_independent_paths
    good = "\x43yes".b
    bad = encode_pointer(127)
    buffer = encode_map([['bad', bad], ['good', good]])
    memory = MaxMind::DB::MemoryReader.new(buffer, is_buffer: true)
    decoder = MaxMind::DB::Decoder.new(memory, 0)

    result = decoder.decode_selected(0, [['bad'], ['good']])

    assert_equal({ 'good' => 'yes' }, result)
    refute(result.found?(['bad']))
    assert(result.failed?(['bad']))
    error = result.error(['bad'])
    assert_instance_of(MaxMind::DB::SelectionError, error)
    assert_equal(['bad'], error.path)
    assert_equal(127, error.offset)
    assert_equal(1, error.length)
    assert_equal(0, error.available)
    assert_match(/offset 127/, error.message)
    assert_match(/boundary 16/, error.message)

    raised = assert_raises(MaxMind::DB::SelectionError) do
      decoder.decode_selected(0, [['bad']])
    end
    assert_equal(127, raised.offset)
    assert_equal(0, raised.available)
  end

  def test_full_decode_and_path_helpers_remain_available
    fixture = record_and_offsets
    memory = MaxMind::DB::MemoryReader.new(fixture[:buffer], is_buffer: true)
    decoder = MaxMind::DB::Decoder.new(memory, 0)

    full, = decoder.decode(fixture[:root])
    assert_equal('xxxxxxxxxxxxxxxxxxxxxxx', full['other'])

    assert_equal('yes', decoder.decode_path(fixture[:root], ['wanted']))
    assert_nil(decoder.decode_path(fixture[:root], ['absent']))
    assert_equal('', decoder.decode_path(fixture[:root], ['empty']))

    selected = decoder.decode(fixture[:root], %w[nested wanted])
    assert_equal({ 'nested' => { 'wanted' => 'yes' } }, selected)
  end

  def test_present_field_is_selectable_when_later_map_bytes_are_missing
    # The map declares two entries, but only the first entry is present.
    buffer = "\xe2\x46wanted\x43yes".b
    memory = MaxMind::DB::MemoryReader.new(buffer, is_buffer: true)
    decoder = MaxMind::DB::Decoder.new(memory, 0)

    assert_equal({ 'wanted' => 'yes' }, decoder.decode_selected(0, [['wanted']]))

    error = assert_raises(MaxMind::DB::SelectionError) do
      decoder.decode_selected(0, [['other']])
    end
    assert_equal(12, error.offset)
    assert_equal(1, error.length)
    assert_equal(0, error.available)
  end
end
