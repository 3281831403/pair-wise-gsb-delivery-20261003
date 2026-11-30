# frozen_string_literal: true

require_relative 'test_helper'

class HeaderTest < Minitest::Test
  def setup
    @headers = Excon::Headers.new
    @headers['Exact-Case'] = 'expected'
    @headers['Another-Fixture'] = 'another'
  end

  def test_stores_and_retrieves_as_received
    assert_equal 'expected', @headers['Exact-Case']
  end

  def test_enumerates_keys_as_received
    assert_includes @headers.keys, 'Exact-Case'
    assert_includes @headers.keys, 'Another-Fixture'
  end

  def test_reads_case_insensitively
    assert_equal 'expected', @headers['EXACT-CASE']
  end

  def test_reads_nil_for_missing_key
    assert_nil @headers['Missing-Header']
  end

  def test_assoc_is_case_insensitive
    # returns the downcased key
    assert_equal %w[exact-case expected], @headers.assoc('exact-Case')
  end

  def test_delete_is_case_insensitive
    @headers['Extra'] = 'yes'

    assert_equal 'yes', @headers.delete('extra')
  end

  def test_delete_missing_key_calls_block
    assert_equal 'called with notpresent', @headers.delete('notpresent') { |key| "called with #{key}" }
  end

  def test_fetch_is_case_insensitive
    assert_equal 'expected', @headers.fetch('exact-CASE')
  end

  def test_fetch_missing_key_returns_default
    assert_equal 'default', @headers.fetch('missing', 'default')
  end

  def test_fetch_missing_key_calls_block
    assert_equal 'got missing', @headers.fetch('missing') { |key| "got #{key}" }
  end

  def test_has_key_is_case_insensitive
    assert @headers.key?('EXACT-case')
    refute @headers.key?('missing')
  end

  def test_values_at_is_case_insensitive
    assert_equal %w[expected another], @headers.values_at('exACT-cASE', 'anotheR-fixturE')
  end

  def test_values_at_returns_nil_for_missing_keys
    assert_equal ['expected', nil], @headers.values_at('exact-case', 'missing-header')
  end

  def test_overwrite_in_other_casing_keeps_first_spelling_and_position
    @headers['Extra-Before'] = 'first'
    @headers['exact-case'] = 'overwritten'

    assert_equal ['Exact-Case', 'Another-Fixture', 'Extra-Before'], @headers.keys
    assert_equal 'overwritten', @headers['Exact-Case']
    assert_equal 'overwritten', @headers['EXACT-CASE']
    assert_equal 3, @headers.size
  end

  def test_overwrite_does_not_duplicate_the_field_on_enumeration_or_wire
    @headers['exact-case'] = 'overwritten'

    assert_equal 1, @headers.keys.count { |key| key.casecmp?('exact-case') }
    wire = Excon::Utils.headers_hash_to_s(@headers)
    assert_equal 1, wire.lines.count { |line| line =~ /\Aexact-case:/i }
  end

  def test_overwrite_keeps_multi_values_carried_by_other_fields
    @headers['X-Tag'] = %w[one two]
    @headers['x-tag'] = 'replaced'

    assert_equal 'replaced', @headers['X-TAG']
    assert_equal [['Exact-Case', 'expected'],
                  ['Another-Fixture', 'another'],
                  ['X-Tag', 'replaced']], @headers.to_a
  end

  def test_multi_value_field_is_enumerated_and_serialized_unchanged
    @headers['X-Tag'] = %w[one two]

    assert_equal %w[one two], @headers['x-tag']
    wire = Excon::Utils.headers_hash_to_s(@headers)
    assert_equal ["X-Tag: one\r\n", "X-Tag: two\r\n"], wire.lines.grep(/\Ax-tag:/i)
  end

  def test_delete_with_other_casing_removes_the_stored_field
    @headers['Extra'] = 'yes'

    assert_equal 'yes', @headers.delete('EXTRA')
    refute @headers.key?('extra')
    refute @headers.key?('Extra')
    assert_equal ['Exact-Case', 'Another-Fixture'], @headers.keys
  end

  def test_delete_keeps_relative_order_of_remaining_fields
    @headers['Z-Last'] = 'z'

    @headers.delete('ANOTHER-FIXTURE')

    assert_equal ['Exact-Case', 'Z-Last'], @headers.keys
  end

  def test_delete_missing_key_block_is_called_once_with_the_asked_key
    calls = []
    result = @headers.delete('Not-Present') { |key| calls << key; "missing #{key}" }

    assert_equal 'missing Not-Present', result
    assert_equal ['Not-Present'], calls
  end

  def test_readding_a_deleted_field_appends_it_with_the_new_spelling
    @headers.delete('EXACT-CASE')
    @headers['exact-case'] = 'new'

    assert_equal ['Another-Fixture', 'exact-case'], @headers.keys
    assert_equal 'new', @headers['Exact-Case']
  end

  def test_merge_without_conflicts_behaves_like_a_plain_hash
    merged = @headers.merge('X-Fresh' => 'fresh', :sym_field => 'sym')

    assert_equal 'fresh', merged['x-fresh']
    assert_equal 'sym', merged['SYM_FIELD']
    assert_equal ['Exact-Case', 'Another-Fixture', 'X-Fresh', :sym_field], merged.keys
    # the receiver is not mutated
    assert_equal ['Exact-Case', 'Another-Fixture'], @headers.keys
  end

  def test_merge_bang_without_conflict_block_folds_casing_conflicts
    @headers.merge!('exact-case' => 'changed', 'X-NEW' => 'new')

    assert_equal ['Exact-Case', 'Another-Fixture', 'X-NEW'], @headers.keys
    assert_equal 'changed', @headers['EXACT-CASE']
    assert_equal 'new', @headers['x-new']
  end

  def test_merge_bang_calls_the_conflict_block_once_with_ruby_arguments
    calls = []
    @headers.merge!('EXACT-CASE' => 'changed') do |key, old_value, new_value|
      calls << [key, old_value, new_value]
      "#{old_value}>#{new_value}"
    end

    assert_equal [['EXACT-CASE', 'expected', 'changed']], calls
    assert_equal 'expected>changed', @headers['exact-case']
    assert_equal ['Exact-Case', 'Another-Fixture'], @headers.keys
  end

  def test_merge_block_result_is_what_fetch_and_the_wire_see
    merged = @headers.merge('exact-case' => 'changed') do |_key, old_value, new_value|
      "#{old_value}|#{new_value}"
    end

    assert_equal 'expected|changed', merged.fetch('EXACT-CASE')
    assert_includes Excon::Utils.headers_hash_to_s(merged), "Exact-Case: expected|changed\r\n"
  end

  def test_merge_bang_block_runs_once_per_conflicting_pair_and_chains_like_hash
    @headers['X-Mode'] = 'a'
    # a plain Hash can still carry two spellings of the same field
    incoming = { 'x-mode' => 'b', 'X-MODE' => 'c' }
    calls = []

    @headers.merge!(incoming) do |key, old_value, new_value|
      calls << [key, old_value, new_value]
      "#{old_value}>#{new_value}"
    end

    assert_equal [['x-mode', 'a', 'b'], ['X-MODE', 'a>b', 'c']], calls
    assert_equal 'a>b>c', @headers['X-Mode']
    assert_equal 1, @headers.keys.count { |key| key.casecmp?('x-mode') }
  end

  def test_merging_two_headers_folds_case_variants
    other = Excon::Headers.new
    other['exact-case'] = 'other'
    other['X-Fresh'] = 'fresh'

    merged = @headers.merge(other)

    assert_equal ['Exact-Case', 'Another-Fixture', 'X-Fresh'], merged.keys
    assert_equal 'other', merged['EXACT-CASE']
  end

  def test_dup_has_an_independent_index
    copy = @headers.dup
    copy['exact-case'] = 'changed'

    assert_equal 'expected', @headers['Exact-Case']
    assert_equal 'changed', copy['Exact-Case']
    assert_equal ['Exact-Case', 'Another-Fixture'], @headers.keys
    assert_equal ['Exact-Case', 'Another-Fixture'], copy.keys
  end

  def test_template_derived_requests_leave_the_template_untouched
    template = Excon::Headers.new
    template['X-Mode'] = 'a'
    template['X-Tag'] = %w[one two]
    template['X-Other'] = 'plain'
    template_keys = template.keys

    first = template.dup
    first['x-mode'] = 'b'
    second = template.dup
    second.delete('X-MODE')
    second['X-Mode'] = 'c'

    assert_equal ['X-Mode', 'X-Tag', 'X-Other'], first.keys
    assert_equal 'b', first['X-MODE']
    assert_equal ['X-Tag', 'X-Other', 'X-Mode'], second.keys
    assert_equal 'c', second['x-mode']
    # the shared template keeps its spelling, position, values and lookups
    assert_equal template_keys, template.keys
    assert_equal 'a', template['x-mode']
    assert_equal %w[one two], template['X-TAG']
  end

  def test_delete_if_keeps_the_case_insensitive_index_in_sync
    # spell the field another way first, so the block only matches by casing
    @headers['exact-case'] = 'changed'

    @headers.delete_if { |key, _| key.casecmp?('Content-Type') }
    assert_equal ['Exact-Case', 'Another-Fixture'], @headers.keys

    @headers.delete_if { |key, _| key.casecmp?('exact-case') }

    refute @headers.key?('exact-case')
    assert_nil @headers['EXACT-CASE']
    assert_equal ['Another-Fixture'], @headers.keys
  end

  def test_keep_if_and_reject_keep_the_index_in_sync
    @headers.keep_if { |key, _| key.casecmp?('exact-case') }

    assert_equal ['Exact-Case'], @headers.keys
    assert @headers.key?('EXACT-CASE')
    refute @headers.key?('another-fixture')

    @headers.reject! { |_key, value| value == 'expected' }

    assert_empty @headers
    refute @headers.key?('exact-case')
  end

  def test_replace_rebuilds_the_index_around_the_new_entries
    @headers.replace('X-Fresh' => 'fresh')

    assert_equal ['X-Fresh'], @headers.keys
    assert_equal 'fresh', @headers['x-fresh']
    refute @headers.key?('exact-case')
  end

  def test_shift_and_clear_drop_the_index_entries
    @headers.shift

    refute @headers.key?('exact-case')
    assert @headers.key?('another-fixture')

    @headers.clear

    assert_empty @headers
    refute @headers.key?('ANOTHER-FIXTURE')
  end
end

# response_header.ru answers GET /foo with MixedCase-Header: MixedCase,
# UPPERCASE-HEADER: UPPERCASE and lowercase-header: lowercase. It's used as a
# proxy, so the request for foo.com reaches it whatever the host.
class HeaderResponseTest < Minitest::Test
  include TestServer
  include WithoutProxyEnv

  test_server :webrick, 'response_header.ru'

  def test_get_header_whatever_the_server_capitalization
    response = request_foo

    assert_equal 'MixedCase', response.get_header('mixedcase-header')
    assert_equal 'UPPERCASE', response.get_header('uppercase-header')
    assert_equal 'lowercase', response.get_header('lowercase-header')
  end

  def test_get_header_whatever_the_key_capitalization
    response = request_foo

    assert_equal 'MixedCase', response.get_header('MIXEDCASE-HEADER')
    assert_equal 'MixedCase', response.get_header('MiXeDcAsE-hEaDeR')
  end

  def test_get_header_returns_nil_for_missing_header
    assert_nil request_foo.get_header('missing')
  end

  private

  def request_foo
    connection = Excon.new('http://foo.com:8080', proxy: 'http://127.0.0.1:9292')
    connection.request(method: :get, path: '/foo')
  end
end
