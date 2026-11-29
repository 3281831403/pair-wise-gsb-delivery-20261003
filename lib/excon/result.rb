# frozen_string_literal: true

module Excon
  # The outcome of one request in a call to Connection#requests_with_results.
  # Each request keeps its position in the original array, so a caller can tell
  # the requests apart without identifying them itself.
  #
  # A result is one of three kinds:
  #
  # - Excon::Result::Complete   - the whole response was read; #response holds it
  # - Excon::Result::Unknown    - the request may have reached the server, but
  #                               its outcome is not known; #error holds the
  #                               transport failure that stopped the batch
  # - Excon::Result::Unattempted - the request was never written, because an
  #                                earlier request's write failed first
  class Result
    # @return [Excon::Response, nil] the response when the request completed, nil otherwise
    attr_reader :response

    # @return [Excon::Error, nil] the transport failure for an unknown request, nil otherwise
    attr_reader :error

    def initialize(response: nil, error: nil)
      @response = response
      @error = error
    end

    # The full response was read.
    def complete?
      is_a?(Complete)
    end

    # The request may have been sent, but its result is not known.
    def unknown?
      is_a?(Unknown)
    end

    # The request was never attempted.
    def unattempted?
      is_a?(Unattempted)
    end

    # A request whose whole response was read off the socket.
    class Complete < Result
      def initialize(response)
        super(response: response)
      end
    end

    # A request that may have reached the server, without a response being read.
    # A write may have gone out in whole or in part (including a request that
    # was already fully written), or the response read failed; the transport
    # error is on #error. Excon does not resend these, since repeating a
    # non-idempotent request could act twice.
    class Unknown < Result
      def initialize(error)
        super(error: error)
      end
    end

    # A request that was never written, because an earlier request's write
    # failed and stopped the batch.
    class Unattempted < Result
    end
  end
end
