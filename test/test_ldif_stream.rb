# -*- ruby encoding: utf-8 -*-

require 'test/unit'
require 'stringio'
require_relative '../lib/net/ldap'

class TestLdifOrderedReader < Test::Unit::TestCase
  CORE_LDIF =
    "version: 1\n# initial\n" \
    "dn: cn=a,dc=lab\ndescription: fir\n st\n\n" \
    "dn: cn=a,dc=lab\ndescription: second\n\n"

  PARTIAL_LDIF = CORE_LDIF + "dn: cn=c,dc=lab\ndescription: half"

  class GetsOnlyInput
    attr_reader :reads

    def initialize(lines)
      @lines = lines.dup
      @reads = 0
    end

    def gets
      @reads += 1
      @lines.shift
    end

    def remaining_count
      @lines.size
    end
  end

  def test_core_file_order_ranges_folded_value_and_header
    reader = Net::LDAP::Dataset::Reader.new(StringIO.new(CORE_LDIF))
    records = reader.each_record.to_a

    assert_equal 2, records.size
    first, second = records

    assert_equal 'cn=a,dc=lab', first.dn
    assert_equal ['first'], first[:description]
    assert_equal [3, 5], first.line_range
    assert_equal [3, 4, 5], first.physical_line_numbers
    assert_equal true, first.complete?
    assert_equal true, first.terminated_by_blank

    description = first.attribute_values(:description).first
    assert_equal 'first', description.value
    assert_equal [4, 5], description.line_numbers
    assert_equal 1, description.fold_breaks.size
    assert_equal 3, description.fold_breaks.first.offset
    assert_equal 5, description.fold_breaks.first.line_number

    assert_equal 'cn=a,dc=lab', second.dn
    assert_equal ['second'], second[:description]
    assert_equal [7, 8], second.line_range
    assert_equal [7, 8], second.physical_line_numbers

    assert_equal '1', reader.version
    assert_equal ['# initial'], reader.comments
    assert_equal ['# initial'], reader.header.comments
    assert_equal [2], reader.comment_events.first.line_numbers
    assert_equal :header, reader.comment_events.first.position
    assert_equal 1, reader.version_events.first.line_number
  end

  def test_event_stream_distinguishes_metadata_comments_and_records
    reader = Net::LDAP::Dataset::Reader.new(StringIO.new(CORE_LDIF))
    events = reader.each_event.to_a

    assert_equal [:version, :comment, :record, :record], events.map(&:first)
    assert_equal '1', events[0][1].value
    assert_equal '# initial', events[1][1].text
    assert_equal :header, events[1][1].position
    assert_equal 'cn=a,dc=lab', events[2][1].dn
    assert_equal 'cn=a,dc=lab', events[3][1].dn
  end

  def test_first_record_is_delivered_before_later_lines_are_read
    input = GetsOnlyInput.new(CORE_LDIF.lines)
    reader = Net::LDAP::Dataset::Reader.new(input)

    first = reader.next_record

    assert_equal 'cn=a,dc=lab', first.dn
    assert_equal [3, 5], first.line_range
    assert_equal 6, input.reads
    assert_equal 3, input.remaining_count

    second = reader.next_record
    assert_equal [7, 8], second.line_range
    assert_equal 9, input.reads
    assert_equal 0, input.remaining_count

    assert_nil reader.next_record
    assert_equal 10, input.reads
  end

  def test_convenience_entry_points_and_ldif_namespace
    reader = Net::LDAP::Dataset.read_ordered_ldif(StringIO.new(CORE_LDIF))
    assert_kind_of Net::LDAP::Dataset::Reader, reader
    assert_kind_of Net::LDAP::Dataset::Reader,
                   Net::LDAP::Dataset.read_ldif_ordered(StringIO.new(CORE_LDIF))
    assert_equal 2, reader.each_record.to_a.size

    records = Net::LDAP::Dataset.read_ldif_records(StringIO.new(CORE_LDIF)).to_a
    assert_equal [['cn=a,dc=lab', 'first'], ['cn=a,dc=lab', 'second']],
                 records.map { |record| [record.dn, record[:description].first] }

    yielded = []
    Net::LDAP::Dataset.read_ldif_records(StringIO.new(CORE_LDIF)) do |record|
      yielded << record.dn
    end
    assert_equal ['cn=a,dc=lab', 'cn=a,dc=lab'], yielded

    assert_equal Net::LDAP::Dataset::Reader, Net::LDAP::LDIF::Reader
    assert_equal Net::LDAP::Dataset::Record, Net::LDAP::LDIF::Record
  end

  def test_legacy_dataset_to_entries_keeps_old_last_dn_contract
    dataset = Net::LDAP::Dataset.read_ldif(StringIO.new(CORE_LDIF))

    assert_equal 1, dataset.size
    entry = dataset.to_entries.first
    assert_kind_of Net::LDAP::Entry, entry
    assert_equal 'cn=a,dc=lab', entry.dn
    assert_equal ['second'], entry[:description]
    assert_equal ['# initial'], dataset.comments
    assert_equal '1', dataset.version
  end

  def test_record_converts_to_entry_with_original_attribute_names
    record = Net::LDAP::Dataset::Reader.new(StringIO.new(CORE_LDIF)).next_record
    entry = record.to_entry

    assert_kind_of Net::LDAP::Entry, entry
    assert_equal 'cn=a,dc=lab', entry.dn
    assert_equal ['first'], entry[:description]
  end

  def test_binary_and_base64_values_use_existing_byte_decoding
    binary = "\x00\x01\x02\xFF".b
    encoded = [binary].pack('m').chomp
    ldif = "version: 1\n# binary\n" \
           "dn: cn=bin,dc=lab\nuserBinary:: #{encoded}\n\n"

    record = Net::LDAP::Dataset::Reader.new(StringIO.new(ldif)).next_record
    value = record[:userbinary].first

    assert_equal binary, value
    assert_equal Encoding::ASCII_8BIT, value.encoding
    assert_equal [3, 4], record.line_range
  end

  def test_folded_base64_dn_keeps_physical_line_ownership
    ldif = "dn:: Q049QmFzZTY0IGRuIHRlc3Qgd2l0aCBjb250aW51YXRpb24gbGluZSxPVT1UZXN0LE9VPVVua\r\n" \
           " XRzLERDPWV4YW1wbGUsREM9Y29t\r\n\r\n"
    record = Net::LDAP::Dataset::Reader.new(StringIO.new(ldif)).next_record

    assert_equal 'CN=Base64 dn test with continuation line,OU=Test,OU=Units,DC=example,DC=com',
                 record.dn
    assert_equal [1, 2], record.line_range
    assert_equal [1, 2], record.physical_line_numbers
  end

  def test_extra_fold_whitespace_matches_legacy_concatenation
    ldif = "dn: cn=x,dc=lab\ndescription: abcdefg\r\n   hijklmn\r\n\r\n"
    record = Net::LDAP::Dataset::Reader.new(StringIO.new(ldif)).next_record
    occurrence = record.attribute_values(:description).first

    assert_equal 'abcdefg  hijklmn', record[:description].first
    assert_equal [2, 3], occurrence.line_numbers
    assert_equal 7, occurrence.fold_breaks.first.offset
    assert_equal 3, occurrence.fold_breaks.first.line_number
  end

  def test_incomplete_tail_is_not_delivered_but_checkpoint_is_available
    reader = Net::LDAP::Dataset::Reader.new(StringIO.new(PARTIAL_LDIF))
    records = reader.each_record.to_a

    assert_equal 2, records.size
    pending = reader.pending_record
    assert_same pending, reader.pending
    assert_same pending, reader.incomplete_record

    assert_not_nil pending
    assert_equal 'cn=c,dc=lab', pending.dn
    assert_equal ['half'], pending[:description]
    assert_equal [10, 11], pending.line_range
    assert_equal false, pending.complete?
    assert_equal :eof_without_blank_separator, pending.pending_reason

    checkpoint = reader.checkpoint
    assert_same checkpoint, reader.resume_checkpoint
    assert_equal 10, reader.resume_line
    assert_equal 10, checkpoint.resume_line
    assert_equal 10, checkpoint.record_start_line
    assert_equal 11, checkpoint.last_read_line
    assert_equal 12, checkpoint.next_line
    assert_equal 11, checkpoint.unterminated_line
  end

  def test_eof_without_blank_can_be_accepted_as_a_final_record
    reader = Net::LDAP::Dataset::Reader.new(
      StringIO.new(PARTIAL_LDIF), eof_terminates: true
    )
    records = reader.each_record.to_a

    assert_equal 3, records.size
    assert_equal 'cn=c,dc=lab', records.last.dn
    assert_equal [10, 11], records.last.line_range
    assert_equal true, records.last.complete?
    assert_nil reader.pending_record
  end

  def test_checkpoint_allows_rereading_tail_with_gets_only_input
    first_reader = Net::LDAP::Dataset::Reader.new(StringIO.new(PARTIAL_LDIF))
    first_reader.each_record.to_a
    checkpoint = first_reader.checkpoint

    tail_lines = PARTIAL_LDIF.lines[(checkpoint.resume_line - 1)..]
    tail_input = GetsOnlyInput.new(tail_lines)
    resumed = Net::LDAP::Dataset::Reader.new(
      tail_input,
      eof_terminates: true,
      line_offset: checkpoint.resume_line - 1
    )
    record = resumed.next_record

    assert_equal 'cn=c,dc=lab', record.dn
    assert_equal ['half'], record[:description]
    assert_equal [10, 11], record.line_range
    assert_equal 3, tail_input.reads
    assert_equal 0, tail_input.remaining_count
  end

  def test_repository_fixture_streams_all_existing_records
    fixture = File.join(__dir__, 'testdata.ldif')

    File.open(fixture, 'rb') do |io|
      reader = Net::LDAP::Dataset::Reader.new(io)
      records = reader.each_record.to_a

      assert_equal 13, records.size
      assert_equal 13, reader.records_delivered
      assert_nil reader.pending_record
      records.each do |record|
        assert_kind_of String, record.dn
        assert !record.dn.empty?
        assert_equal record.line_range, [record.start_line, record.end_line]
        assert_equal record.line_numbers.first, record.start_line
        assert_equal record.line_numbers.last, record.end_line
      end
    end
  end
end
