# frozen_string_literal: true

require 'json'
require 'maxmind/db'
require 'minitest/autorun'

# Self-contained audit tests. Every database is built from in-memory bytes so
# the suite does not depend on the test/data fixture submodule.
class AuditTest < Minitest::Test
  # map {
  #   a: uint16(7),                       offsets 3..4   (short encoding)
  #   b: uint32(7),                       offsets 7..11  (wide encoding)
  #   c: pointer(data offset 7)           offsets 14..15
  # }
  CANONICAL_BUFFER = [
    0xe3,
    0x41, 0x61,
    0xa1, 0x07,
    0x41, 0x62,
    0xc4, 0x00, 0x00, 0x00, 0x07,
    0x41, 0x63,
    0x20, 0x07,
  ].pack('C*').b.freeze

  A_RANGE = [3, 5].freeze
  B_RANGE = [7, 12].freeze
  C_RANGE = [14, 16].freeze
  DATA_START = 256 + 16

  def decoder_for(buffer = CANONICAL_BUFFER, base = 0, **options)
    io = MaxMind::DB::MemoryReader.new(buffer, is_buffer: true)
    MaxMind::DB::Decoder.new(io, base, false, **options)
  end

  def audit_report(buffer = CANONICAL_BUFFER, **options)
    decoder_for(buffer).audit(0, **options)
  end

  def test_plain_decode_still_returns_the_familiar_values
    record, end_offset = decoder_for.decode(0)

    assert_equal({ 'a' => 7, 'b' => 7, 'c' => 7 }, record)
    assert_equal(CANONICAL_BUFFER.bytesize, end_offset)
  end

  def test_report_links_fields_to_types_paths_and_bytes
    report = audit_report
    a = report['a']
    b = report['b']
    c = report['c']

    assert_equal(%w[a b c], report.top_entries.map(&:path_string))
    assert_equal(['a'], a.path)
    assert_equal(:uint16, a.type)
    assert_equal('uint16', a.type_name)
    assert_equal(7, a.value)
    assert_equal(A_RANGE, a.range)
    assert_equal([4, 5], a.payload_range)
    assert_equal(2, a.type_width)

    assert_equal(:uint32, b.type)
    assert_equal('uint32', b.type_name)
    assert_equal(B_RANGE, b.range)
    assert_equal([8, 12], b.payload_range)

    assert_equal(:pointer, c.type)
    assert_equal('pointer', c.type_name)
    assert_equal('uint32', c.resolved_type_name)
    assert_equal(:uint32, c.resolved_type)
    assert_equal(C_RANGE, c.range)
    assert_equal(B_RANGE[0], c.physical_offset)

    pointer = c.pointer
    assert_equal(14, pointer['site_offset'])
    assert_equal(16, pointer['site_end'])
    assert_equal([14, 16], pointer['reference_range'])
    assert_equal(0, pointer['pointer_size_class'])
    assert_equal(7, pointer['encoded_target'])
    assert_equal(7, pointer['target_offset'])

    definition = c.definition
    assert_equal(B_RANGE, [definition['start'], definition['end']])
    assert_equal('uint32', definition['type_name'])
    assert_equal(4, definition['size'])
    assert_equal([8, 12], [definition['payload_start'], definition['payload_end']])
  end

  def test_two_fields_share_one_physical_value
    report = audit_report
    group = report.shared_groups.fetch(0)

    assert_equal(1, report.shared_groups.length)
    assert_equal(7, group['physical_offset'])
    assert_equal('uint32', group['type'])
    assert_equal(%w[b c], group['fields'])
    assert_equal(%w[c], report['b'].shared_with)
    assert_equal(%w[b], report['c'].shared_with)
    assert_empty(report['a'].shared_with)

    site = report.pointer_sites.fetch(0)
    assert_equal(['c'], site['path'])
    assert_equal(14, site['site_offset'])
    assert_equal(16, site['site_end'])
    assert_equal(7, site['target_offset'])
    assert_equal(B_RANGE, site['target_range'])
    assert_equal('uint32', site['target_type'])
  end

  def test_reported_ranges_pass_memory_byte_readbacks
    io = MaxMind::DB::MemoryReader.new(CANONICAL_BUFFER, is_buffer: true)
    report = audit_report

    a = report['a']
    a_bytes = io.read(a.start_offset, a.end_offset - a.start_offset)
    assert_equal("\xa1\x07".b, a_bytes)
    assert_equal(7, io.read(a.payload_range[0], 1).unpack1('C'))
    assert_equal(7, a_bytes.byteslice(1).rjust(2, "\x00").unpack1('n'))

    b = report['b']
    b_bytes = io.read(b.start_offset, b.end_offset - b.start_offset)
    assert_equal("\xc4\x00\x00\x00\x07".b, b_bytes)
    assert_equal(7, io.read(*b.payload_range.then { |r| [r[0], r[1] - r[0]] }).unpack1('N'))

    c = report['c']
    c_bytes = io.read(c.start_offset, c.end_offset - c.start_offset)
    assert_equal("\x20\x07".b, c_bytes)
    decoded_target = ((c_bytes.getbyte(0) & 0x7) << 8) | c_bytes.getbyte(1)
    assert_equal(c.pointer['target_offset'], decoded_target)

    definition = c.definition
    target_bytes = io.read(definition['start'], definition['end'] - definition['start'])
    assert_equal(b_bytes, target_bytes)
    assert_equal(7, target_bytes.byteslice(1, 4).unpack1('N'))
  end

  def test_selection_and_missing_paths_have_real_locations
    decoder = decoder_for
    selected = decoder.audit(0, fields: %w[c a])

    assert_equal(%w[c a], selected.entries.map(&:path_string))
    assert_equal(:pointer, selected['c'].type)
    assert_equal(:uint16, selected['a'].type)
    assert_equal(%w[b c], selected.shared_groups.fetch(0)['fields'])
    assert_equal({ 'a' => 7, 'b' => 7, 'c' => 7 }, decoder.decode(0).first)

    missing = decoder.audit(0, fields: ['missing'])
    issue = missing.issues.fetch(0)
    assert_equal(:field_not_found, issue.code)
    assert_equal(['missing'], issue.path)
    assert_equal(0, issue.offset)
    assert_equal(CANONICAL_BUFFER.bytesize, issue.end_offset)

    through_scalar = decoder.audit(0, fields: [['a', 'nested']])
    issue = through_scalar.issues.fetch(0)
    assert_equal(:path_through_scalar, issue.code)
    assert_equal(A_RANGE[0], issue.offset)
    assert_equal(A_RANGE[1], issue.end_offset)
  end

  def test_repeated_pointer_sites_keep_concrete_positions
    builder = RepeatedScenario.new
    report = decoder_for(builder.buffer).audit(0)

    assert_equal(%w[c d e], report.pointer_sites.map { |site| site['path'].first })
    assert_equal([builder.c_site, builder.d_site, builder.e_site],
                 report.pointer_sites.map { |site| site['site_offset'] })
    assert_equal([builder.c_site + 2, builder.d_site + 2, builder.e_site + 2],
                 report.pointer_sites.map { |site| site['site_end'] })

    b_group = report.shared_groups.find { |group| group['physical_offset'] == builder.b_value }
    a_group = report.shared_groups.find { |group| group['physical_offset'] == builder.a_value }
    assert_equal(%w[b c d], b_group['fields'])
    assert_equal(%w[a e], a_group['fields'])
    assert_equal(report.to_h, report.to_h)
    assert_equal(report.to_h, decoder_for(builder.buffer).audit(0).to_h)
  end

  def test_audit_through_db_uses_file_offsets_and_keeps_get
    full = build_full_database(CANONICAL_BUFFER)
    reader = MaxMind::DB.new(full, mode: MaxMind::DB::MODE_PARAM_IS_BUFFER)

    begin
      assert_equal({ 'a' => 7, 'b' => 7, 'c' => 7 }, reader.get('1.1.1.1'))
      report = reader.audit('1.1.1.1')

      assert_equal(DATA_START + A_RANGE[0], report['a'].start_offset)
      assert_equal(DATA_START + B_RANGE[0], report['b'].start_offset)
      assert_equal(DATA_START + C_RANGE[0], report['c'].start_offset)
      assert_equal(DATA_START + B_RANGE[0], report['c'].pointer['target_offset'])

      assert_equal("\xa1\x07".b,
                   full.byteslice(report['a'].start_offset, 2))
      assert_equal("\xc4\x00\x00\x00\x07".b,
                   full.byteslice(report['b'].start_offset, 5))
      assert_equal("\x20\x07".b,
                   full.byteslice(report['c'].start_offset, 2))
      assert_equal("\xc4\x00\x00\x00\x07".b,
                   full.byteslice(report['c'].definition['start'],
                                  report['c'].definition['end'] -
                                  report['c'].definition['start']))

      assert_equal(%w[b c], report.shared_groups.fetch(0)['fields'])
      assert_equal(7, reader.get('1.1.1.1')['c'])
    ensure
      reader.close
    end
  end

  def test_audit_still_enforces_decode_limits
    cyclic = "\x01\x04\x20\x00".b
    error = assert_raises(MaxMind::DB::InvalidDatabaseError) do
      decoder_for(cyclic, max_depth: 4).audit(0)
    end
    assert_match(/maximum depth/, error.message)

    assert_raises(MaxMind::DB::InvalidDatabaseError) do
      decoder_for(CANONICAL_BUFFER, max_values: 1).audit(0)
    end
  end

  def build_full_database(scenario)
    node_count = 32
    record_size = 32
    tree = ''.b
    node_count.times do |index|
      next_node = index + 1
      right = index == node_count - 1 ? 48 : next_node
      tree << [next_node].pack('N') << [right].pack('N')
    end

    metadata = build_metadata_map(node_count, record_size)
    tree + ("\x00".b * 16) + scenario +
      "\xAB\xCD\xEFMaxMind.com".b + metadata
  end

  def build_metadata_map(node_count, record_size)
    [
      0xe9,
      0x4a, *'node_count'.bytes, 0xa1, node_count,
      0x4b, *'record_size'.bytes, 0xa1, record_size,
      0x4a, *'ip_version'.bytes, 0xa1, 4,
      0x4d, *'database_type'.bytes, 0x44, *'test'.bytes,
      0x49, *'languages'.bytes, 0x01, 0x04, 0x42, *'en'.bytes,
      0x5b, *'binary_format_major_version'.bytes, 0xa1, 2,
      0x5b, *'binary_format_minor_version'.bytes, 0xa0,
      0x4b, *'build_epoch'.bytes, 0x00, 0x02,
      0x4b, *'description'.bytes, 0x42, *'hi'.bytes,
    ].flatten.pack('C*').b
  end

  class RepeatedScenario
    attr_reader :buffer, :a_value, :b_value, :c_site, :d_site, :e_site

    def initialize
      parts = [[0xe5].pack('C').b]
      parts << string('a')
      @a_value = parts.sum(&:bytesize)
      parts << uint16_one(7)
      parts << string('b')
      @b_value = parts.sum(&:bytesize)
      parts << uint32_four(7)
      parts << string('c')
      @c_site = parts.sum(&:bytesize)
      parts << pointer_one(@b_value)
      parts << string('d')
      @d_site = parts.sum(&:bytesize)
      parts << pointer_one(@b_value)
      parts << string('e')
      @e_site = parts.sum(&:bytesize)
      parts << pointer_one(@a_value)
      @buffer = parts.join
    end

    private

    def string(text)
      [(0x40 | text.bytesize), *text.bytes].pack('C*').b
    end

    def uint16_one(value)
      [0xa1, value].pack('C*').b
    end

    def uint32_four(value)
      [0xc4, 0, 0, 0, value].pack('C*').b
    end

    def pointer_one(target)
      [(0x20 | ((target >> 8) & 0x7)), target & 0xff].pack('C*').b
    end
  end
end
