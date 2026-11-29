# frozen_string_literal: true

require_relative 'test_helper'

# A retry can repeat the request, but it can't take back the response bytes a
# :response_block has already been handed. So a request that fails partway
# through its body is only retried when the block can #rewind, or when the
# block hasn't seen any byte yet. Without a block, excon buffers the body
# itself, so dropping a partial read and starting over is safe.
#
# interrupted_response.rb promises 9 bytes with Content-Length. The first
# request to each path breaks off: paths ending in after_abc send 'abc'
# first, the others send nothing. Later requests to the same path answer in
# full with 'abc123456', so a test can tell a retry from no retry.
class InterruptedResponseTest < Minitest::Test
  include TestServer
  include WithoutProxyEnv

  test_server :exec, 'interrupted_response.rb'

  # A :response_block that records the chunks it gets and can start over.
  class RewindingReceiver
    attr_reader :chunks, :rewinds

    def initialize
      @chunks = []
      @rewinds = 0
    end

    def call(chunk, _remaining, _total)
      @chunks << chunk
    end

    def rewind
      @rewinds += 1
      @chunks.clear
    end
  end

  def test_partly_delivered_body_is_not_retried_for_block_without_rewind
    chunks = []

    assert_raises(Excon::Error::Socket) do
      # the first answer breaks off and the second would be complete, so
      # reaching this error shows that no retry delivered the full body
      connection.request(
        method: :get, path: '/flaky/plain/after_abc', idempotent: true,
        response_block: ->(chunk, _remaining, _total) { chunks << chunk }
      )
    end

    # the bytes the block already got are kept, not delivered a second time
    assert_equal ['abc'], chunks
  end

  def test_failure_before_any_body_is_retried_for_block_without_rewind
    chunks = []

    connection.request(
      method: :get, path: '/flaky/plain/before_body', idempotent: true,
      response_block: ->(chunk, _remaining, _total) { chunks << chunk }
    )

    # the block had seen nothing, so retrying cost it no repeated bytes
    assert_equal ['abc123456'], chunks
  end

  def test_partly_delivered_body_is_retried_for_block_that_rewinds
    receiver = RewindingReceiver.new

    response = connection.request(
      method: :get, path: '/flaky/rewinding/after_abc', idempotent: true,
      response_block: receiver
    )

    # the block was rewound once, and only the retry's body remains
    assert_equal 1, receiver.rewinds
    assert_equal ['abc123456'], receiver.chunks
    assert_equal '', response.body
  end

  def test_partly_read_body_is_retried_without_a_response_block
    response = connection.request(method: :get, path: '/flaky/buffered/after_abc', idempotent: true)

    # excon buffered the body for itself, so dropping the partial read is safe
    assert_equal 'abc123456', response.body
  end

  private

  def connection
    Excon.new('http://127.0.0.1:9292')
  end
end
