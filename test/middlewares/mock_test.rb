# frozen_string_literal: true

require_relative '../test_helper'

# With mock: true, the Mock middleware (a default) answers a request from the
# first stub (newest first) whose request params all match, without touching
# the network, so none of these hosts need to exist. A stub's response is
# either a hash or a block called with the request params. A request with no
# matching stub raises StubNotFound, unless allow_unstubbed_requests is set.
# A stub :body matches a request body IO's contents, which are read only if a
# stub actually needs them, and left open and at the position they were at.
module MockTestHelpers
  def teardown
    Excon.stubs.clear
    super
  end

  private

  def connection
    Excon.new('http://127.0.0.1:9292', mock: true)
  end

  # Returns the chunks a request yields to a :response_block.
  def collect_chunks(**request_params)
    chunks = []
    connection.request(**request_params, response_block: ->(chunk, _remaining, _total) { chunks << chunk })
    chunks
  end

  def request_with_empty_response_block(**request_params)
    connection.request(**request_params, response_block: ->(_, _, _) {})
  end
end

class MockStubTest < Minitest::Test
  include WithoutProxyEnv
  include MockTestHelpers

  def test_stub_without_response_raises
    assert_raises(ArgumentError) { Excon.stub({}) }
  end

  def test_stub_with_both_response_and_block_raises
    assert_raises(ArgumentError) { Excon.stub({}, {}) { nil } }
  end

  def test_request_without_stub_raises
    assert_raises(Excon::Errors::StubNotFound) do
      connection.request(method: :get, path: '/content-length/100')
    end
  end

  def test_request_not_matching_stub_raises
    Excon.stub({ method: :post }, { body: 'body' })

    assert_raises(Excon::Errors::StubNotFound) do
      Excon.get('http://127.0.0.1:9292/', mock: true)
    end
  end

  def test_stub_returns_response_params
    Excon.stub({ method: :get }, { body: 'body', status: 200 })

    response = connection.request(method: :get, path: '/content-length/100')

    assert_equal 'body', response.body
    assert_equal({}, response.headers)
    assert_equal 200, response.status
  end

  def test_stub_yields_body_to_response_block
    Excon.stub({ method: :get }, { body: 'body', status: 200 })

    assert_equal ['body'], collect_chunks(method: :get, path: '/content-length/100')
  end

  def test_stub_body_is_empty_with_response_block
    Excon.stub({ method: :get }, { body: 'body', status: 200 })

    response = request_with_empty_response_block(method: :get, path: '/content-length/100')

    assert_equal '', response.body
  end

  def test_stub_matches_file_body_against_its_contents
    file_path = data_path('xs')
    Excon.stub({ body: File.read(file_path), method: :get }, { status: 200 })

    response = File.open(file_path) do |file|
      connection.request(body: file, method: :get, path: '/')
    end

    assert_equal 200, response.status
  end

  def test_request_with_non_string_body_raises
    Excon.stub({ body: 42, method: :get }, { status: 200 })

    assert_raises(Excon::Errors::InvalidStub) do
      connection.request(body: 42, method: :get, path: '/')
    end
  end

  def test_long_body_is_yielded_in_chunks
    Excon.stub({}, { body: 'x' * (Excon::DEFAULT_CHUNK_SIZE + 1) })

    chunks = collect_chunks(method: :get, path: '/content-length/100')

    assert_equal 2, chunks.length
    assert_equal 'x' * Excon::DEFAULT_CHUNK_SIZE, chunks[0]
    assert_equal 'x', chunks[1]
  end

  def test_long_body_is_empty_with_response_block
    Excon.stub({}, { body: 'x' * (Excon::DEFAULT_CHUNK_SIZE + 1) })

    response = request_with_empty_response_block(method: :get, path: '/content-length/100')

    assert_equal '', response.body
  end

  def test_unexpected_status_raises_with_response
    Excon.stub({}, { status: 404, body: 'Not Found' })

    error = assert_raises(Excon::Errors::NotFound) do
      connection.request(expects: 200, method: :get, path: '/')
    end

    assert_instance_of Excon::Response, error.response
  end

  def test_unexpected_status_does_not_call_response_block
    Excon.stub({}, { status: 404, body: 'Not Found' })

    assert_raises(Excon::Errors::NotFound) do
      connection.request(
        expects: 200, method: :get, path: '/', response_block: proc { flunk 'response_block was called' }
      )
    end
  end
end

# A stub that matches on :body compares the request body IO's contents. The
# IO belongs to the caller, may be part-read already, and may be used again
# after the request, so matching leaves it open at the position it was at.
# Reading it is done only when a stub's match actually needs the whole body
# (its other params matched, and its :body is a String or Regexp), once
# between candidates, and not at all for a request decided by other params.
class MockStubBodyIOTest < Minitest::Test
  include WithoutProxyEnv
  include MockTestHelpers

  # raised by a stub block, to check it reaches the caller unchanged
  class StubResponseError < StandardError; end

  # a StringIO that counts reads, to show how often a body is read
  class CountingStringIO < StringIO
    attr_reader :reads

    def read(*args)
      @reads = (@reads || 0) + 1
      super
    end
  end

  # 'abcdef', read partway, as a caller borrowing the IO may have left it
  def body_io
    io = CountingStringIO.new('abcdef')
    io.pos = 2
    io
  end

  def assert_left_as_found(io)
    refute_predicate io, :closed?, 'request body IO should stay open'
    assert_equal 2, io.pos, 'request body IO should be left where it was'
  end

  def test_candidates_share_one_read_of_the_body
    body = body_io
    # the newest stub is checked first and its :body does not match; the older
    # one does, so both candidates need the whole body
    Excon.stub({ body: 'abcdef', method: :post, path: '/upload' }, { status: 200 })
    Excon.stub({ body: 'something else', method: :post, path: '/upload' }, { status: 500 })

    response = connection.request(body: body, method: :post, path: '/upload')

    assert_equal 200, response.status
    assert_equal 1, body.reads
    assert_left_as_found(body)
  end

  def test_no_matching_stub_leaves_body_where_it_was
    body = body_io
    Excon.stub({ body: 'something else', method: :post, path: '/upload' }, { status: 200 })

    assert_raises(Excon::Errors::StubNotFound) do
      connection.request(body: body, method: :post, path: '/upload')
    end

    assert_equal 1, body.reads
    assert_left_as_found(body)
  end

  def test_stub_block_that_raises_leaves_body_where_it_was
    body = body_io
    Excon.stub({ body: 'abcdef', method: :post, path: '/upload' }) do
      raise StubResponseError, 'from stub'
    end

    error = assert_raises(StubResponseError) do
      connection.request(body: body, method: :post, path: '/upload')
    end

    # the exception is reported as the stub raised it
    assert_equal 'from stub', error.message
    assert_equal 1, body.reads
    assert_left_as_found(body)
  end

  def test_matching_does_not_replace_the_callers_body_io
    body = body_io
    received = nil
    Excon.stub({ body: 'abcdef', method: :post, path: '/upload' }) do |params|
      received = params[:body]
      { status: 200 }
    end

    response = connection.request(body: body, method: :post, path: '/upload')

    assert_equal 200, response.status
    assert_same body, received
    assert_left_as_found(body)
  end

  def test_stub_for_leaves_request_body_io_in_place
    body = body_io
    stub = Excon.stub({ body: 'abcdef' }, {})

    request_params = { body: body, method: :post }
    assert_same stub, Excon.stub_for(request_params)

    assert_same body, request_params[:body]
    assert_left_as_found(body)
  end

  def test_request_decided_by_method_and_path_does_not_read_body
    body = body_io
    Excon.stub({ method: :post, path: '/upload' }, { status: 200 })

    response = connection.request(body: body, method: :post, path: '/upload')

    assert_equal 200, response.status
    assert_nil body.reads, 'body was read for a stub that matches without it'
    assert_left_as_found(body)
  end

  def test_candidate_with_other_params_unmatched_does_not_read_body
    body = body_io
    # the newest stub's :body would match, but its path does not, so its body
    # match is never reached; the older stub matches without a :body
    Excon.stub({ body: 'abcdef', method: :post, path: '/other' }, { status: 500 })
    Excon.stub({ method: :post, path: '/upload' }, { status: 200 })

    response = connection.request(body: body, method: :post, path: '/upload')

    assert_equal 200, response.status
    assert_nil body.reads, 'body was read for a candidate that other params ruled out'
    assert_left_as_found(body)
  end

  # A pipe can't report or seek to a position, so its contents can't be read
  # for matching without consuming them.

  def test_unseekable_body_is_untouched_by_a_stub_matching_without_body
    reader, writer = IO.pipe
    writer.write('abcdef')
    Excon.stub({ method: :post, path: '/upload' }, { status: 200 })

    response = connection.request(body: reader, method: :post, path: '/upload')

    assert_equal 200, response.status
    assert_equal 'abcdef', reader.read(6), 'unseekable body should not have been read'
    refute_predicate reader, :closed?
  ensure
    reader&.close
    writer&.close
  end

  def test_unseekable_body_needed_for_matching_raises_without_reading
    reader, writer = IO.pipe
    writer.write('abcdef')
    Excon.stub({ body: 'abcdef', method: :post, path: '/upload' }, { status: 200 })

    error = assert_raises(Excon::Errors::InvalidStub) do
      connection.request(body: reader, method: :post, path: '/upload')
    end

    assert_match(/can not be rewound/, error.message)
    assert_equal 'abcdef', reader.read(6), 'failing to match should not have read the body'
    refute_predicate reader, :closed?
  ensure
    reader&.close
    writer&.close
  end
end

# A stub's :url is split into host, path, port, query and scheme (and an
# Authorization header for any userinfo), each matched separately.
class MockStubUrlTest < Minitest::Test
  include WithoutProxyEnv
  include MockTestHelpers

  def test_url_without_trailing_slash_matches_request_without_it
    Excon.stub({ url: 'http://example.com' }, { body: 'body', status: 200 })

    response = Excon.get('http://example.com', mock: true)

    assert_equal 200, response.status
    assert_equal 'body', response.body
  end

  def test_url_without_trailing_slash_matches_request_with_it
    Excon.stub({ url: 'http://example.com' }, { body: 'body', status: 200 })

    response = Excon.get('http://example.com/', mock: true)

    assert_equal 200, response.status
    assert_equal 'body', response.body
  end

  def test_url_query_matches_query_in_url
    Excon.stub({ url: 'http://example.com?foo=bar' }, { body: 'body', status: 200 })

    response = Excon.get('http://example.com?foo=bar', mock: true)

    assert_equal 200, response.status
    assert_equal 'body', response.body
  end

  def test_url_query_matches_query_hash
    Excon.stub({ url: 'http://example.com?foo=bar' }, { body: 'body', status: 200 })

    response = Excon.get('http://example.com', query: { 'foo' => 'bar' }, mock: true)

    assert_equal 200, response.status
    assert_equal 'body', response.body
  end

  def test_url_escaped_query_matches_query_in_url
    Excon.stub({ url: 'http://example.com?a=b+c' }, { body: 'body', status: 200 })

    response = Excon.get('http://example.com?a=b+c', mock: true)

    assert_equal 200, response.status
    assert_equal 'body', response.body
  end

  def test_url_escaped_query_matches_query_hash
    # the hash value is escaped, so 'b c' becomes 'b+c'
    Excon.stub({ url: 'http://example.com?a=b+c' }, { body: 'body', status: 200 })

    response = Excon.get('http://example.com', query: { 'a' => 'b c' }, mock: true)

    assert_equal 200, response.status
    assert_equal 'body', response.body
  end

  def test_url_with_userinfo_matches
    Excon.stub({ url: 'https://user:pass@foo.bar.com:9999/baz?quux=true' }, { status: 200 })

    response = Excon.new('https://user:pass@foo.bar.com:9999/baz?quux=true', mock: true).get(expects: 200)

    assert_equal 200, response.status
  end
end

# A block stub is called with the request params, plus any Regexp matches in
# params[:captures], and returns the response params.
class MockBlockStubTest < Minitest::Test
  include WithoutProxyEnv
  include MockTestHelpers

  # the headers excon sends by default
  REQUEST_HEADERS = {
    'Accept' => '*/*',
    'Accept-Encoding' => 'deflate, gzip',
    'Host' => '127.0.0.1:9292',
    'User-Agent' => "excon/#{Excon::VERSION}"
  }.freeze

  def stub_echo
    Excon.stub({ body: 'body', method: :get }) do |params|
      { body: params[:body], headers: params[:headers], status: 200 }
    end
  end

  def test_block_receives_regexp_captures
    Excon.stub({ path: %r{/tests/(\S+)} }) do |params|
      { body: params[:captures][:path].first, status: 200 }
    end

    response = connection.request(method: :get, path: '/tests/test')

    assert_equal 'test', response.body
    assert_equal({}, response.headers)
    assert_equal 200, response.status
  end

  def test_block_receives_request_params
    stub_echo

    response = connection.request(body: 'body', method: :get, path: '/content-length/100')

    assert_equal 'body', response.body
    assert_equal REQUEST_HEADERS, response.headers
    assert_equal 200, response.status
  end

  def test_block_response_body_is_yielded_to_response_block
    stub_echo

    assert_equal ['body'], collect_chunks(body: 'body', method: :get, path: '/content-length/100')
  end

  def test_block_response_body_is_empty_with_response_block
    stub_echo

    response = request_with_empty_response_block(body: 'body', method: :get, path: '/content-length/100')

    assert_equal '', response.body
  end
end

class MockStubRegistryTest < Minitest::Test
  include WithoutProxyEnv
  include MockTestHelpers

  def test_stub_for_returns_matching_stub
    Excon.stub({}, {})

    assert_equal [{}, {}], Excon.stub_for({})
  end

  def test_unstub_returns_removed_stub
    Excon.stub({}, {})

    assert_equal [{}, {}], Excon.unstub({})
    assert_raises(Excon::Errors::StubNotFound) { connection.request(method: :get) }
  end

  def test_unstub_matches_regexp_param_by_equality
    request_params = { path: %r{/path} }
    Excon.stub(request_params, {})

    assert_equal [{ path: %r{/path} }, {}], Excon.unstub(request_params)
  end

  # stub_for adds :captures to the params it's given; Excon.stub keeps a copy,
  # so that doesn't add a :captures key the stub would then have to match

  def test_stub_for_with_stubbed_params_leaves_stub_matching
    request_params = { path: '/x' }
    Excon.stub(request_params, { body: 'x' })
    Excon.stub_for(request_params)

    assert_equal 'x', Excon.get('http://127.0.0.1:9292/x', mock: true).body
  end

  def test_unstub_removing_newer_stub_leaves_older_stub_matching
    request_params = { path: '/x' }
    Excon.stub(request_params, { body: 'x' })
    Excon.stub({}, { body: 'any' })

    assert_equal [{}, { body: 'any' }], Excon.unstub(request_params)
    assert_equal 'x', Excon.get('http://127.0.0.1:9292/x', mock: true).body
  end

  def test_stub_leaves_callers_params_unchanged
    request_params = { method: 'GET', path: '/x' }
    Excon.stub(request_params, {})

    assert_equal({ method: 'GET', path: '/x' }, request_params)
  end

  def test_unstub_without_matching_stub_returns_nil
    assert_nil Excon.unstub({})
  end

  def test_global_stubs_are_shared_across_threads
    Excon.stub({}, { body: '1' })

    # both threads see the newest stub, added by the other thread
    assert_equal '2', stub_and_request_on_another_thread('2')
    assert_equal '2', connection.request(method: :get).body
  end

  def test_local_stubs_are_per_thread
    with_local_stubs do
      Excon.stub({}, { body: '1' })

      assert_equal '2', stub_and_request_on_another_thread('2')
      # the other thread's stub isn't visible here
      assert_equal '1', connection.request(method: :get).body
    end
  end

  private

  def stub_and_request_on_another_thread(body)
    Thread.new do
      Excon.stub({}, { body: body })
      connection.request(method: :get).body
    end.value
  end

  def with_local_stubs
    original_defaults = Excon.defaults
    Excon.defaults = Excon.defaults.merge(stubs: :local)
    yield
  ensure
    Excon.stubs.clear
    Excon.defaults = original_defaults
  end
end

# The Mock middleware counts each request a stub answers, keyed by the stub
# object Excon.stub returns (so two identical stubs are counted apart).
# Excon.stub_call_count reads a count; Excon.verify_stubs raises StubNotCalled
# if any stub (or any of the stubs passed to it) has a count of zero.
class MockStubCallCountTest < Minitest::Test
  include WithoutProxyEnv
  include MockTestHelpers

  def test_stub_call_count_is_zero_before_any_request
    stub = Excon.stub({}, {})

    assert_equal 0, Excon.stub_call_count(stub)
  end

  def test_stub_call_count_counts_each_matched_request
    stub = Excon.stub({}, {})
    2.times { connection.request(method: :get) }

    assert_equal 2, Excon.stub_call_count(stub)
  end

  def test_stub_call_count_ignores_requests_matching_another_stub
    get_stub = Excon.stub({ method: :get }, {})
    Excon.stub({ method: :post }, {})
    connection.request(method: :post)

    assert_equal 0, Excon.stub_call_count(get_stub)
  end

  def test_stub_for_does_not_count_as_call
    stub = Excon.stub({}, {})
    Excon.stub_for({})

    assert_equal 0, Excon.stub_call_count(stub)
  end

  def test_stub_for_returns_stub_with_its_count
    Excon.stub({}, {})
    connection.request(method: :get)

    assert_equal 1, Excon.stub_call_count(Excon.stub_for({}))
  end

  def test_block_stub_that_raises_still_counts
    stub = Excon.stub({}) { raise ArgumentError, 'from stub' }

    assert_raises(ArgumentError) { connection.request(method: :get) }
    assert_equal 1, Excon.stub_call_count(stub)
  end

  def test_older_identical_stub_is_not_counted
    older = Excon.stub({ path: '/x' }, {})
    newer = Excon.stub({ path: '/x' }, {})
    connection.request(method: :get, path: '/x')

    # the newest matching stub answers; equal stubs are still counted apart
    assert_equal 1, Excon.stub_call_count(newer)
    assert_equal 0, Excon.stub_call_count(older)
  end

  def test_stub_added_directly_to_stubs_is_counted
    stub = [{}, {}]
    Excon.stubs.unshift(stub)
    connection.request(method: :get)

    assert_equal 1, Excon.stub_call_count(stub)
  end

  def test_cleared_stub_count_is_dropped_when_next_stub_is_added
    stub = Excon.stub({}, {})
    connection.request(method: :get)
    Excon.stubs.clear
    Excon.stub({}, {})

    assert_equal 0, Excon.stub_call_count(stub)
  end

  def test_local_stub_call_counts_are_per_thread
    with_local_stubs do
      stub = Excon.stub({}, {})
      connection.request(method: :get)

      # another thread has its own counts, which don't include this stub
      assert_equal 0, Thread.new { Excon.stub_call_count(stub) }.value
      assert_equal 1, Excon.stub_call_count(stub)
    end
  end

  def test_verify_stubs_returns_true_when_all_stubs_called
    Excon.stub({ method: :get }, {})
    Excon.stub({ method: :post }, {})
    connection.request(method: :get)
    connection.request(method: :post)

    assert Excon.verify_stubs
  end

  def test_verify_stubs_returns_true_without_stubs
    assert Excon.verify_stubs
  end

  def test_verify_stubs_raises_when_a_stub_was_not_called
    Excon.stub({ method: :get }, {})
    Excon.stub({ method: :post, path: '/never' }, {})
    connection.request(method: :get)

    error = assert_raises(Excon::Error::StubNotCalled) { Excon.verify_stubs }
    assert_match(/1 of 2 stubs not called/, error.message)
    assert_match(%r{"/never"}, error.message)
    refute_match(/:get/, error.message)
  end

  def test_verify_stubs_raises_legacy_errors_class
    Excon.stub({}, {})

    assert_raises(Excon::Errors::StubNotCalled) { Excon.verify_stubs }
  end

  def test_verify_stubs_with_stubs_checks_only_those
    Excon.stub({}, { body: 'fallback' })
    stub = Excon.stub({ path: '/x' }, {})
    connection.request(method: :get, path: '/x')

    # the uncalled catch-all stub isn't checked
    assert Excon.verify_stubs(stub)
  end

  def test_verify_stubs_with_stubs_raises_for_uncalled_one
    called = Excon.stub({ path: '/x' }, {})
    uncalled = Excon.stub({ path: '/y' }, {})
    connection.request(method: :get, path: '/x')

    assert_raises(Excon::Error::StubNotCalled) { Excon.verify_stubs(called, uncalled) }
  end

  private

  def with_local_stubs
    original_defaults = Excon.defaults
    Excon.defaults = Excon.defaults.merge(stubs: :local)
    yield
  ensure
    Excon.stubs.clear
    Excon.defaults = original_defaults
  end
end

# allow_unstubbed_requests sends a request that matches no stub to the server.
class MockUnstubbedRequestTest < Minitest::Test
  include TestServer
  include WithoutProxyEnv
  include MockTestHelpers

  test_server :exec, 'good_ipv4.rb'

  def test_allow_unstubbed_requests_sends_request
    Excon.stub({ path: '/echo/request_count' }, { body: 'body' })

    response = Excon.get('http://127.0.0.1:9292/echo/request', mock: true, allow_unstubbed_requests: true)

    assert_equal 200, response.status
    refute_equal 'body', response.body
  end
end
