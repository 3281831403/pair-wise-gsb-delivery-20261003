# frozen_string_literal: true

module HTTP
  # Retriable performance ran out of attempts
  class OutOfRetriesError < Error
    # The last response received before failure
    #
    # @example
    #   error.response
    #
    # @return [HTTP::Response, nil] the last response received
    # @api public
    attr_accessor :response

    # Alias for {#response}, emphasizing that it is the last response seen
    #
    # @return [HTTP::Response, nil]
    # @api public
    alias last_response response

    # Number of request attempts that were actually made
    #
    # @example
    #   error.attempts # => 1
    #
    # @return [Integer]
    # @api public
    attr_accessor :attempts

    # Alias for {#attempts}
    #
    # @return [Integer]
    # @api public
    alias attempt attempts

    # Aliases for {#attempts}
    #
    # @return [Integer]
    # @api public
    alias attempts_made attempts

    # @return [Integer]
    # @api public
    alias attempt_count attempts

    # Why retrying stopped
    #
    # @example
    #   error.reason # => :deadline_exceeded
    #
    # @return [Symbol, nil] one of `:out_of_retries`, `:deadline_exceeded`, or
    #   `:cancelled`
    # @api public
    attr_accessor :reason

    # Alias for {#reason}
    #
    # @return [Symbol, nil]
    # @api public
    alias stop_reason reason

    # Alias for {#reason}
    #
    # @return [Symbol, nil]
    # @api public
    alias retry_reason reason

    # Reason supplied by the caller when a wait was cancelled
    #
    # @example
    #   error.cancel_reason # => :shutdown
    #
    # @return [Object, nil]
    # @api public
    attr_accessor :cancel_reason

    # Alias for {#cancel_reason}
    #
    # @return [Object, nil]
    # @api public
    alias cancellation_reason cancel_reason

    # Monotonic time spent in the complete retry sequence
    #
    # @return [Numeric, nil]
    # @api public
    attr_accessor :elapsed

    # Total time actually spent sleeping between attempts
    #
    # @return [Numeric, nil]
    # @api public
    attr_accessor :waited

    # Deadline used by the retry sequence, if any
    #
    # @return [Numeric, nil]
    # @api public
    attr_accessor :deadline

    # The last response status, if a response was received
    #
    # @return [HTTP::Response::Status, nil]
    # @api public
    def status
      response&.status
    end

    # Alias for {#status}
    #
    # @return [HTTP::Response::Status, nil]
    # @api public
    alias last_status status

    # Whether retrying stopped because the deadline was reached
    #
    # @return [Boolean]
    # @api public
    def deadline_exceeded?
      reason == :deadline_exceeded
    end

    # Whether retrying stopped because all attempts were used
    #
    # @return [Boolean]
    # @api public
    def out_of_retries?
      reason == :out_of_retries
    end

    # Whether retrying stopped because a caller cancelled the wait
    #
    # @return [Boolean]
    # @api public
    def cancelled?
      reason == :cancelled
    end
    alias canceled? cancelled?

    # Set the underlying exception
    #
    # @example
    #   error.cause = original_error
    #
    # @return [Exception, nil]
    # @api public
    attr_writer :cause

    # Returns the cause of the error
    #
    # @example
    #   error.cause
    #
    # @api public
    # @return [Exception, nil]
    def cause
      @cause || super
    end
  end
end
