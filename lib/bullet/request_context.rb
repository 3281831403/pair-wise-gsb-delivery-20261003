# frozen_string_literal: true

module Bullet
  # Carries the per-request Bullet analysis state for a response whose body is
  # consumed lazily, after the Rack middleware has returned. Each iterable
  # response gets its own context, so two interleaved responses (A.each,
  # B.each, A.close, B.close) never read or overwrite each other's registries
  # or notifications.
  #
  # The context is closed exactly once, when the body is closed (or abandoned
  # through an error). Any notifications discovered after the response headers
  # were delivered are then sent through the out-of-channel notifiers; the
  # already-sent response body and headers are never modified.
  class RequestContext
    # Final state written when the context is shut down.
    #   :completed     - every chunk was iterated and close ran
    #   :closed_early  - close ran before the client consumed any chunk
    #   :abandoned     - a consumer error interrupted iteration before close
    CLOSING_STATUSES = %i[completed closed_early abandoned].freeze

    attr_reader :id, :env, :events, :notifications_delivered
    attr_accessor :closing_status

    def initialize(id, env, state)
      @id = id
      @env = env
      @state = state
      @events = []
      @closing_status = nil
      @notifications_delivered = 0
      @consumed = false
      @closed = false
      @consumer_error = nil
    end

    # Run a block with this context's analysis state installed, restoring the
    # state that was active on the current fiber/thread afterwards.
    def activate
      previous = Bullet.snapshot_request_state
      Bullet.restore_request_state(@state)
      yield
    ensure
      Bullet.restore_request_state(previous)
    end

    def record_consume
      @consumed = true
      @events << { context: @id, phase: :consume, status: :active }
    end

    def record_consumer_error(error)
      @consumed = true
      @consumer_error = error
      @events << { context: @id, phase: :consume, status: :raised, error: error.class }
    end

    # Shut the context down a single time and flush deferred notifications.
    # Returns the closing status so callers (and specs) can distinguish a
    # fully consumed body from an early close or a consumer error.
    def finish
      return @closing_status if @closed

      @closed = true
      @closing_status = determine_closing_status
      @events << { context: @id, phase: :close, status: @closing_status }
      deliver_notifications
      Bullet.end_request
      @closing_status
    end

    def closed?
      @closed
    end

    def consumed?
      @consumed
    end

    def consumer_error
      @consumer_error
    end

    private

    def determine_closing_status
      return :abandoned if @consumer_error
      return :closed_early unless @consumed

      :completed
    end

    def deliver_notifications
      activate do
        next unless Bullet.start? && Bullet.notification?

        collector = Bullet.notification_collector
        @notifications_delivered = collector.collection.size
        Bullet.perform_out_of_channel_notifications(@env)
      end
    end
  end
end
