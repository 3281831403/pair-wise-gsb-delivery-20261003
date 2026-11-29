# frozen_string_literal: true

require_relative 'test_helper'

# Connection#requests_with_results pipelines requests on one connection and,
# instead of raising on a transport failure, returns one Excon::Result per
# request in the original request order:
#
# - Excon::Result::Complete    - the whole response was read
# - Excon::Result::Unknown     - the request may have been sent, but its result
#                                is not known (the batch's transport error is on
#                                #error); excon does not resend it
# - Excon::Result::Unattempted - the request was never written, because an
#                                earlier request's write failed
#
# A real transport failure always resets the connection, so the next call opens
# a fresh socket and reads only its own responses. Each fixture fails a
# connection whose first request is GET /a (closing the socket) and serves any
# other connection as a healthy keep-alive connection that answers "1", so the
# recovery batch opens a fresh connection of its own.
class PipelineResultsTest < Minitest::Test
  include TestServer

  # A body bigger than the socket send buffer, so its write keeps going until
  # the server's close is reported and fails, instead of fitting in the buffer.
  LARGE_BODY = 'x' * (5 * 1024 * 1024)

  def requests
    [
      { method: :get, path: '/a' },
      { method: :get, path: '/b' },
      { method: :get, path: '/c' }
    ]
  end

  def connection
    Excon.new('http://127.0.0.1:9292', persistent: true)
  end

  def assert_complete(result, body)
    assert_predicate result, :complete?
    assert_equal body, result.response.body
  end

  def assert_unknown(result, error_class = Excon::Error::Socket)
    assert_predicate result, :unknown?
    assert_instance_of error_class, result.error
    result.error
  end

  def assert_unattempted(result)
    assert_predicate result, :unattempted?
    assert_nil result.error
    assert_nil result.response
  end

  # The failure resets the connection, so the next batch opens a fresh socket
  # and reads a response that belongs to it alone.
  def assert_next_batch_reads_its_own_response(failed_requests)
    conn = connection
    conn.requests_with_results(failed_requests)

    next_results = conn.requests_with_results([{ method: :get, path: '/next' }])
    assert_complete(next_results.first, '1')
  end

  # Read failure: the server answers A fully, then closes before B's response.
  class ReadFailureTest < PipelineResultsTest
    test_server :exec, 'pipeline_read_failure.rb'

    def test_keeps_the_completed_response_and_marks_the_rest_unknown
      results = connection.requests_with_results(requests)

      assert_complete results[0], 'a'
      error = assert_unknown results[1]
      assert_unknown results[2]
      assert_same error, results[2].error
    end

    def test_resets_the_connection_so_the_next_batch_reads_its_own_responses
      assert_next_batch_reads_its_own_response(requests)
    end

    def test_requests_still_raises_the_transport_error
      error = assert_raises(Excon::Error::Socket) do
        connection.requests(requests)
      end
      assert_kind_of Excon::Error::Socket, error
    end
  end

  # Write failure: the server reads one request head and closes the socket.
  # The large POST fills the send buffer, so writing B fails.
  class WriteFailureTest < PipelineResultsTest
    test_server :exec, 'pipeline_write_failure.rb'

    def write_failure_requests
      [
        { method: :get, path: '/a' },
        { method: :post, path: '/b', body: LARGE_BODY,
          headers: { 'Content-Length' => LARGE_BODY.bytesize.to_s } },
        { method: :get, path: '/c' }
      ]
    end

    def test_marks_written_and_failed_requests_unknown_and_the_rest_unattempted
      results = connection.requests_with_results(write_failure_requests)

      # A was fully written and B's write failed partway: both may have reached
      # the server; C was never written.
      error = assert_unknown results[0]
      assert_unknown results[1]
      assert_same error, results[1].error
      assert_unattempted results[2]
    end

    def test_resets_the_connection_so_the_next_batch_reads_its_own_responses
      assert_next_batch_reads_its_own_response(write_failure_requests)
    end

    def test_requests_still_raises_the_transport_error
      assert_raises(Excon::Error::Socket) do
        connection.requests(write_failure_requests)
      end
    end
  end

  # No server needed: an empty batch must not touch the reusable connection.
  class EmptyBatchTest < PipelineResultsTest
    def test_requests_with_results_returns_an_empty_list_without_touching_the_socket
      conn = connection
      conn.requests_with_results([])

      # nothing was connected: the socket cache is still empty
      assert_empty conn.send(:sockets).values
    end

    def test_batch_requests_with_results_returns_an_empty_list
      assert_empty connection.batch_requests_with_results([])
      assert_empty connection.batch_requests([])
    end
  end

  # A successful batch returns Complete results in request order.
  class SuccessTest < PipelineResultsTest
    test_server :exec, 'good_ipv4.rb'

    def test_every_request_completes_in_order
      results = connection.requests_with_results(
        [{ method: :get, path: '/content-length/simple' },
         { method: :get, path: '/chunked/simple' }]
      )

      assert_complete results[0], 'hello world'
      assert_complete results[1], 'hello world'
    end

    def test_batch_requests_with_results_concatenates_each_batch
      request = { method: :get, path: '/echo/request_count' }

      results = connection.batch_requests_with_results([request, request, request, request], 2)

      assert_equal [true, true, true, true], results.map(&:complete?)
      # one persistent connection across batches: counts 1, 2, 3, 4
      assert_equal(%w[1 2 3 4], results.map { |result| result.response.body })
    end

    # A non-transport error is not a transport outcome: the whole response was
    # read and the socket stays usable, so the HTTP status error propagates
    # through both methods instead of becoming an Unknown result.
    def test_an_http_status_error_still_raises_and_leaves_the_socket_usable
      params = { method: :get, path: '/not-found', expects: 200 }

      assert_raises(Excon::Error::NotFound) do
        connection.requests([params])
      end
      assert_raises(Excon::Error::NotFound) do
        connection.requests_with_results([params])
      end

      # the socket was not reset: the next request reuses this connection
      assert_equal '1', connection.request(
        method: :get, path: '/echo/request_count'
      ).body
    end
  end
end
