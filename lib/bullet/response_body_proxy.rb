# frozen_string_literal: true

module Bullet
  # Wraps an iterable Rack response body so that queries triggered while the
  # client consumes chunks (or while the body is closed) are still attributed
  # to the request that produced the body. Each proxy owns a RequestContext,
  # keeping concurrent or interleaved responses isolated.
  #
  # The wrapped body and its yielded chunks are never modified: diagnostics
  # discovered after the headers were delivered can only be sent out of
  # channel when the context closes.
  class ResponseBodyProxy
    def initialize(body, context)
      @body = body
      @context = context
    end

    def each
      return enum_for(:each) unless block_given?

      @context.activate do
        begin
          @body.each do |chunk|
            @context.record_consume
            yield chunk
          end
        rescue StandardError => error
          @context.record_consumer_error(error)
          raise
        end
      end
    end

    def close
      @body.close if @body.respond_to?(:close)
    ensure
      @context.finish
    end

    def respond_to_missing?(name, include_private = false)
      @body.respond_to?(name, include_private) || super
    end

    def method_missing(name, *args, &block)
      if @body.respond_to?(name)
        @body.public_send(name, *args, &block)
      else
        super
      end
    end
  end
end
