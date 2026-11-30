# frozen_string_literal: true

require_relative 'test_helper'

# request_headers.ru answers POST / with the request headers it received, one
# "name: value" line each (names lowercased, with "_" for "-"), in the order
# they were sent.
class RequestHeadersTest < Minitest::Test
  include TestServer

  test_server :webrick, 'request_headers.ru'

  def test_sends_nil_header_with_empty_value
    response = Excon.post('http://localhost:9292', headers: { one: 1, two: nil, three: 3 })

    assert_includes response.body, 'two:'
  end

  def test_sends_host_header_first
    response = Excon.post('http://localhost:9292/')

    assert_equal 'host: localhost:9292', response.body.lines.first.chomp
  end

  def test_overrides_default_headers_regardless_of_casing
    connection = Excon.new('http://127.0.0.1:9292')
    response = connection.post(headers: { 'accept' => 'application/json' })

    # only the given value, not Excon's default 'Accept: */*' as well
    assert_equal ['accept: application/json'], response.body.lines.map(&:chomp).grep(/\Aaccept:/)
  end

  def test_wire_never_lists_a_case_variant_field_twice
    connection = Excon.new('http://127.0.0.1:9292')
    response = connection.post(headers: { 'X-Mode' => 'a', 'x-mode' => 'b' })

    assert_equal ['x_mode: b'], response.body.lines.map(&:chomp).grep(/\Ax_mode:/)
  end
end

# Exercises Excon::Headers through an actual Excon::Connection without a
# network: the Mock middleware answers locally while Connection still runs the
# request assembly (defaults merge, Host hoisting, header serialization).
class ConnectionHeadersMockTest < Minitest::Test
  include WithoutProxyEnv

  def setup
    Excon.defaults[:mock] = true
    @template = Excon::Headers.new
    @template['X-Mode'] = 'a'
    @template['X-Tag'] = %w[one two]
    @template['X-Other'] = 'plain'
    @connection = Excon.new('http://127.0.0.1:9292', headers: @template)
  end

  def teardown
    Excon.stubs.clear
    Excon.defaults[:mock] = false
  end

  def test_two_requests_derived_from_one_template_each_send_one_field
    sent = []
    Excon.stub({}) do |params|
      sent << params[:headers]
      { status: 200, body: 'ok' }
    end

    first = @template.dup
    first['x-mode'] = 'b'
    @connection.post(headers: first)

    second = @template.dup
    second.delete('X-MODE')
    second['X-Mode'] = 'c'
    @connection.post(headers: second)

    assert_equal 2, sent.size
    assert_wire_headers sent[0], 'X-Mode' => 'b',
                                 'X-Tag' => %w[one two],
                                 'X-Other' => 'plain'
    assert_wire_headers sent[1], 'X-Mode' => 'c',
                                 'X-Tag' => %w[one two],
                                 'X-Other' => 'plain'
  end

  def test_parent_template_is_unchanged_after_the_requests
    Excon.stub({}, status: 200, body: 'ok')

    first = @template.dup
    first['x-mode'] = 'b'
    second = @template.dup
    second.delete('X-MODE')
    second['X-Mode'] = 'c'
    @connection.post(headers: first)
    @connection.post(headers: second)

    assert_equal [['X-Mode', 'a'], ['X-Tag', %w[one two]], ['X-Other', 'plain']],
                 @template.to_a
    assert_equal 'a', @template['x-mode']
    assert_equal 'a', @template['X-MODE']
    assert_equal %w[one two], @template['x-tag']
  end

  def test_merge_conflict_block_then_fetch_delete_and_enumeration_in_one_request
    block_calls = []
    Excon.stub({}) do |params|
      headers = Excon::Headers.new.merge!(params[:headers])
      merged = headers.merge('x-mode' => 'merged') do |key, old_value, new_value|
        block_calls << [key, old_value, new_value]
        "#{old_value}|#{new_value}"
      end
      fetched = merged.fetch('X-MODE')
      deleted = merged.delete('x-mode')
      {
        status: 200,
        body: '',
        headers: {
          'Fetched' => fetched,
          'Deleted' => deleted,
          'Still-Present' => merged.key?('x-mode').to_s,
          # the fields left after deleting X-Mode, in enumeration order
          'Remaining' => merged.keys.select { |key| key.to_s.start_with?('X-') }.join(',')
        }
      }
    end

    response = @connection.post(headers: @template.dup)

    assert_equal [['x-mode', 'a', 'merged']], block_calls
    assert_equal 'a|merged', response.headers['Fetched']
    assert_equal 'a|merged', response.headers['Deleted']
    assert_equal 'false', response.headers['Still-Present']
    assert_equal 'X-Tag,X-Other', response.headers['Remaining']
  end

  def test_plain_hash_request_headers_without_conflicts_still_work
    Excon.stub({}) do |params|
      { status: 200, body: Excon::Utils.headers_hash_to_s(params[:headers]) }
    end

    response = @connection.post(headers: { 'X-Fresh' => 'fresh' })

    assert_includes response.body, "X-Fresh: fresh\r\n"
    assert_includes response.body, "X-Mode: a\r\n"
  end

  private

  # Asserts the assembled request headers carry each field exactly once, with
  # the canonical spelling preserved and (for Arrays) every value serialized.
  def assert_wire_headers(headers, expectations)
    expectations.each do |name, value|
      matching_keys = headers.keys.select { |key| key.to_s.casecmp?(name) }
      assert_equal [name], matching_keys, "field #{name} enumerated once"
      assert_equal value, headers[matching_keys.first]
      wire = Excon::Utils.headers_hash_to_s(headers)
      lines = wire.lines.grep(/\A#{Regexp.escape(name)}:/i)
      expected = [value].flatten.map { |item| "#{name}: #{item}\r\n" }
      assert_equal expected, lines
    end
  end
end
