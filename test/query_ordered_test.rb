# frozen_string_literal: true

require_relative 'test_helper'

# A gateway that validates a signature over the exact query string needs the
# pairs it receives in a fixed order, with repeated keys in place and a
# distinction between a bare key (no '='), an empty value ('key=') and a value.
# An Array query gives that: an ordered list of [key, value] pairs, sent in
# order, with nil as the bare key and '' as an empty value. An empty list is
# an explicit override that clears a connection default query.
#
# These tests drive Excon's public request entry point against a raw, in
# process TCP server that records the request target it actually receives. The
# first +fail_first+ connections are closed without a response, which Excon
# raises as an Excon::Error::Socket and retries for an :idempotent request.
class OrderedQueryTransport
  OK_RESPONSE = "HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok"

  attr_reader :request_lines

  def initialize(fail_first: 0)
    @fail_first = fail_first
    @mutex = Mutex.new
    @request_lines = []
    @server = TCPServer.new('127.0.0.1', 0)
    @thread = Thread.new { accept_loop }
  end

  def url
    "http://127.0.0.1:#{@server.addr[1]}"
  end

  def stop
    @server.close
    @thread.kill.join
  end

  # The request target (path + query) from each request, in arrival order.
  def request_targets
    @mutex.synchronize { @request_lines.dup }
  end

  private

  def accept_loop
    loop do
      client = @server.accept
      Thread.new(client) { |socket| handle(socket) }
    end
  rescue IOError
    # the server was closed in stop; nothing left to accept
  end

  def handle(socket)
    socket.binmode
    target = read_target(socket)
    if record(target) <= @fail_first
      socket.close # EOF without a response: a retriable socket error
    else
      socket.write(OK_RESPONSE)
    end
  rescue IOError, SystemCallError
    # the client went away mid-request
  ensure
    socket.close unless socket.closed?
  end

  def read_target(socket)
    head = +''
    while (line = socket.gets("\r\n"))
      head << line
      break if line == "\r\n"
    end
    head.lines.first.split(/\s+/)[1]
  end

  def record(target)
    @mutex.synchronize do
      @request_lines << target
      @request_lines.size
    end
  end
end

# Middleware that appends a pair to the request's query from the error path,
# i.e. after the failed first send but before the Idempotent middleware
# retries. It records the query objects the request entry point handed it, so
# a test can prove they are request-scoped snapshots rather than the caller's
# list.
class QueryMutatingMiddleware < Excon::Middleware::Base
  EXTRA_PAIR = %w[injected yes].freeze

  def self.seen
    @seen ||= []
  end

  def self.reset
    @seen = []
  end

  def request_call(datum)
    self.class.seen << datum[:query].object_id
    @stack.request_call(datum)
  end

  def error_call(datum)
    datum[:query] << EXTRA_PAIR unless datum[:query].include?(EXTRA_PAIR)
    @stack.error_call(datum)
  end
end

class OrderedQueryTest < Minitest::Test
  include WithoutProxyEnv

  ORDERED_PAIRS = [['tag', 'A'], ['mode', nil], ['tag', 'B'], ['q', '']].freeze
  ORDERED_TARGET = '/things?tag=A&mode&tag=B&q='

  def setup
    super
    QueryMutatingMiddleware.reset
  end

  def teardown
    @transport&.stop
    super
  end

  # No-retry control: the public request entry point serializes the ordered
  # list once, with the bare key and empty value expressed distinctly.
  def test_ordered_pairs_are_sent_in_order_with_bare_key_and_empty_value
    @transport = OrderedQueryTransport.new
    response = get(ORDERED_PAIRS.map(&:dup))

    assert_equal 200, response.status
    assert_equal [ORDERED_TARGET], @transport.request_targets
  end

  # The top-level Excon.get entry point builds its own connection and applies
  # the same ordered serialization.
  def test_top_level_get_entry_point_serializes_the_ordered_pairs
    @transport = OrderedQueryTransport.new
    response = Excon.get("#{@transport.url}/things", query: ORDERED_PAIRS.map(&:dup))

    assert_equal 200, response.status
    assert_equal [ORDERED_TARGET], @transport.request_targets
  end

  # An idempotent request that fails once and retries sends the identical
  # request line both times, even though a callback mutates the query list
  # between the two sends.
  def test_idempotent_retry_resends_the_original_pairs_despite_callback_mutation
    @transport = OrderedQueryTransport.new(fail_first: 1)
    pairs = ORDERED_PAIRS.map(&:dup)
    response = connection.request(
      method: :get, path: '/things', query: pairs,
      idempotent: true, retry_limit: 2,
      middlewares: Excon.defaults[:middlewares] + [QueryMutatingMiddleware]
    )

    assert_equal 200, response.status
    assert_equal [ORDERED_TARGET, ORDERED_TARGET], @transport.request_targets
    assert_snapshot_isolated_from(pairs)
  end

  # After the request (and its retries) are over, a fresh request reads the
  # caller's list again, so a change made outside the request is used.
  def test_a_later_request_picks_up_changes_to_the_callers_list
    @transport = OrderedQueryTransport.new
    client = connection
    pairs = ORDERED_PAIRS.map(&:dup)
    get(pairs, client: client)

    pairs << ['later', '1']
    get(pairs, client: client)

    assert_equal(
      [ORDERED_TARGET, "#{ORDERED_TARGET}&later=1"],
      @transport.request_targets
    )
  end

  # A connection default Array query applies to requests that omit :query, a
  # request's own Array replaces it, and an empty Array explicitly clears it;
  # the default is back on the next request.
  def test_connection_default_is_overridden_cleared_and_then_resumed
    @transport = OrderedQueryTransport.new
    client = Excon.new(@transport.url, query: [['default', '1']])

    client.request(method: :get, path: '/p')
    client.request(method: :get, path: '/p', query: [['override', '2']])
    client.request(method: :get, path: '/p', query: [])
    client.request(method: :get, path: '/p')

    assert_equal(
      ['/p?default=1', '/p?override=2', '/p', '/p?default=1'],
      @transport.request_targets
    )
  end

  # Spaces are form-escaped to '+' and reserved delimiters are percent-escaped
  # in both keys and values, matching the Hash path's CGI escaping.
  def test_array_keys_and_values_are_escaped
    @transport = OrderedQueryTransport.new
    connection.request(method: :get, path: '/e',
                       query: [['a b', 'x y'], ['c', 'a&b=c?d#e']])

    assert_equal ['/e?a+b=x+y&c=a%26b%3Dc%3Fd%23e'], @transport.request_targets
  end

  # The legacy inputs keep working unchanged: a Hash is sorted by key and
  # escaped (nil a bare key), a String is sent byte for byte, pre-encoded.
  def test_hash_and_string_queries_keep_their_legacy_behavior
    @transport = OrderedQueryTransport.new
    client = connection
    client.request(method: :get, path: '/h', query: { 'b' => '2', 'a' => '1', 'nilk' => nil })
    client.request(method: :get, path: '/s', query: 'x=1&y=a%20b&mode')

    assert_equal(
      ['/h?a=1&b=2&nilk', '/s?x=1&y=a%20b&mode'],
      @transport.request_targets
    )
  end

  private

  def get(query, client: connection)
    client.request(method: :get, path: '/things', query: query)
  end

  def connection
    Excon.new(@transport.url)
  end

  def assert_snapshot_isolated_from(pairs)
    # every request_call saw a request-scoped snapshot, never the caller's list
    refute_includes QueryMutatingMiddleware.seen, pairs.object_id
    # one request_call per attempt: the failed first send and the one retry
    assert_equal 2, QueryMutatingMiddleware.seen.size
    # the pair the middleware injected stays inside the request, leaving the
    # caller's list untouched
    refute_includes pairs, QueryMutatingMiddleware::EXTRA_PAIR
    assert_equal ORDERED_PAIRS, pairs
  end
end

# Unit-level coverage of Excon::Utils.query_string for the ordered Array form,
# including its edge cases; the end-to-end wire behavior is covered above.
class QueryStringArrayTest < Minitest::Test
  def test_array_keeps_order_duplicates_bare_key_and_empty_value
    datum = { query: [['tag', 'A'], ['mode', nil], ['tag', 'B'], ['q', '']] }

    assert_equal '?tag=A&mode&tag=B&q=', Excon::Utils.query_string(datum)
  end

  def test_array_accepts_a_bare_one_element_pair
    assert_equal '?mode&k=v', Excon::Utils.query_string(query: [['mode'], ['k', 'v']])
  end

  def test_empty_array_sends_no_query
    assert_equal '', Excon::Utils.query_string(query: [])
  end

  def test_array_escapes_like_the_hash_path
    datum = { query: [['a b', 'x y'], ['c', 'a&b=c?d#e']] }

    assert_equal '?a+b=x+y&c=a%26b%3Dc%3Fd%23e', Excon::Utils.query_string(datum)
  end

  def test_string_query_is_sent_unchanged
    assert_equal '?x=1&mode', Excon::Utils.query_string(query: 'x=1&mode')
  end
end
