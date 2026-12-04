# frozen_string_literal: true

module Support
  class AppDouble
    def call(_env)
      env = @env
      [status, headers, response]
    end

    attr_writer :status

    attr_writer :headers

    def headers
      @headers ||= { 'Content-Type' => 'text/html' }
      @headers
    end

    attr_writer :response

    private

    def status
      @status || 200
    end

    def response
      @response || ResponseDouble.new
    end
  end

  class ResponseDouble
    def initialize(actual_body = nil)
      @actual_body = actual_body
    end

    def body
      @body ||= '<html><head></head><body></body></html>'
    end

    attr_writer :body

    def each
      yield body
    end

    def close; end
  end

  # Local iterable body double used to exercise deferred (streaming) responses.
  # Each consumed chunk runs an optional hook so a spec can simulate a query
  # being detected while the client is pulling the next segment.
  class IterableBodyDouble
    attr_reader :closed_count, :each_count

    def initialize(chunks = %w[chunk-1 chunk-2], &on_chunk)
      @chunks = chunks
      @on_chunk = on_chunk
      @each_count = 0
      @closed_count = 0
    end

    def each
      return enum_for(:each) unless block_given?

      @chunks.each do |chunk|
        @each_count += 1
        @on_chunk&.call(chunk, @each_count)
        yield chunk
      end
    end

    def close
      @closed_count += 1
    end
  end

  # Iterable body that raises from its first segment, modeling an app which
  # fails while generating the first chunk of a streamed response.
  class RaisingIterableBodyDouble < IterableBodyDouble
    def initialize(error_message = 'boom')
      super([])
      @error_message = error_message
    end

    def each
      return enum_for(:each) unless block_given?

      @each_count += 1
      raise StandardError, @error_message
    end
  end

  # Countable out-of-channel notification receiver. Registered as an active
  # notifier for the duration of a spec, it records every delivered
  # notification payload instead of talking to an external service.
  class CountingNotifier
    class << self
      def deliveries
        @deliveries ||= []
      end

      def reset!
        @deliveries = []
      end

      def active?
        true
      end

      def out_of_channel_notify(data)
        deliveries << data
      end

      def inline_notify(data)
        deliveries << data
      end
    end
  end
end
