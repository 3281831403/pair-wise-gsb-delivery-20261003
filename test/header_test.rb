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
    assert @headers.include?('EXACT-case')
    assert @headers.member?('EXACT-case')
    refute @headers.key?('missing')
  end

  def test_values_at_is_case_insensitive
    assert_equal %w[expected another], @headers.values_at('exACT-cASE', 'anotheR-fixturE')
  end

  def test_values_at_returns_nil_for_missing_keys
    assert_equal ['expected', nil], @headers.values_at('exact-case', 'missing-header')
  end

  def test_merge_overrides_same_name_in_another_case
    merged = @headers.merge('exact-CASE' => 'overridden')

    assert_equal ['another', 'overridden'], merged.values_at('Another-Fixture', 'Exact-Case')
    assert_equal %w[Another-Fixture exact-CASE], merged.keys
  end

  def test_merge_leaves_the_original_alone
    @headers.merge('Exact-Case' => 'overridden', 'Extra' => 'yes')

    assert_equal 'expected', @headers['Exact-Case']
    refute @headers.key?('Extra')
  end

  def test_dup_does_not_write_back_to_the_original
    copy = @headers.dup
    copy['Extra'] = 'yes'
    copy.delete('Exact-Case')

    assert_equal 'expected', @headers['Exact-Case']
    refute @headers.key?('Extra')
  end

  def test_delete_if_keeps_lookup_and_enumeration_consistent
    @headers.delete_if { |key, _| key.casecmp?('exact-case') }

    refute @headers.key?('Exact-Case')
    assert_nil @headers['EXACT-CASE']
    assert_equal ['Another-Fixture'], @headers.keys
  end

  def test_merge_bang_returns_the_headers
    assert_same @headers, @headers.merge!('Extra' => 'yes')
  end

  # A wrapper derives two requests from one template: the original headers, and
  # a copy that overrides a header, then drops it.
  def test_derived_copy_overrides_and_deletes_without_touching_the_template
    template = Excon::Headers.new
    template['X-Mode'] = 'a'

    derived = template.merge('x-mode' => 'b')
    # the override replaces the template's casing, rather than sitting beside it
    assert_equal [['x-mode', 'b']], derived.to_a
    assert_equal 'b', derived['X-MODE']

    derived.delete('X-MODE')
    assert_nil derived['x-mode']
    refute derived.key?('X-MODE')
    assert_empty derived

    assert_equal 'a', template['X-MODE']
    assert_equal [['X-Mode', 'a']], template.to_a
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
