# frozen_string_literal: true

module Kafka
  # Manages the pause state of a partition.
  #
  # The processing of messages in a partition can be paused, e.g. if there was
  # an exception during processing. This could be caused by a downstream service
  # not being available. A typical way of solving such an issue is to back off
  # for a little while and then try again. In order to do that, _pause_ the
  # partition.
  class Pause
    # A single, self-consistent observation of the pause state, suitable for
    # monitoring.
    #
    # Every field is derived from exactly one sample of the configured clock,
    # so a reading taken with a non-monotonic clock never contradicts itself.
    # Taking a reading has no side effects: in particular it does not resume an
    # expired pause and does not consume any backoff attempts.
    #
    # @!attribute paused?
    #   @return [Boolean] whether the partition is currently paused. A pause
    #     that has reached its recovery time is still reported as paused until
    #     {#resume!} is called.
    # @!attribute elapsed_time
    #   @return [Integer, Float] the number of seconds elapsed since the current
    #     pause started, based on the single clock sample. This is clamped to
    #     zero when the clock has moved backwards past the start of the pause,
    #     and is zero while the partition is not paused.
    # @!attribute recovered?
    #   @return [Boolean] whether the pause has reached its recovery time. A
    #     pause without a timeout can only be resumed manually, so this stays
    #     false until {#resume!} is called.
    # @!attribute ends_at
    #   @return [nil, Integer, Float] the point in time at which the pause
    #     reaches its recovery time, or nil when no timeout is set (manual
    #     recovery only) or the partition is not paused.
    Reading = Struct.new(:paused?, :elapsed_time, :recovered?, :ends_at)

    def initialize(clock: Time)
      @clock = clock
      @started_at = nil
      @pauses = 0
      @timeout = nil
      @max_timeout = nil
      @exponential_backoff = false
    end

    # Mark the partition as paused.
    #
    # If exponential backoff is enabled, each subsequent pause of a partition will
    # cause a doubling of the actual timeout, i.e. for pause number _n_, the actual
    # timeout will be _2^n * timeout_.
    #
    # Only when {#reset!} is called is this state cleared.
    #
    # @param timeout [nil, Integer] if specified, the partition will automatically
    #   resume after this many seconds.
    # @param exponential_backoff [Boolean] whether to enable exponential timeouts.
    def pause!(timeout: nil, max_timeout: nil, exponential_backoff: false)
      @started_at = @clock.now
      @timeout = timeout
      @max_timeout = max_timeout
      @exponential_backoff = exponential_backoff
      @pauses += 1
    end

    # Resumes the partition.
    #
    # The number of pauses is still retained, and if the partition is paused again
    # it may be with an exponential backoff.
    def resume!
      @started_at = nil
      @timeout = nil
      @max_timeout = nil
    end

    # Whether the partition is currently paused. The pause may have expired, in which
    # case {#expired?} should be checked as well.
    def paused?
      # This is nil if we're not currently paused.
      !@started_at.nil?
    end

    # The number of seconds the partition has been paused, according to the
    # configured clock.
    #
    # Returns zero when the partition is not paused. A clock that has moved
    # backwards past the start of the current pause can't produce a negative
    # duration, so zero is returned in that case too.
    def pause_duration
      if paused?
        [@clock.now - @started_at, 0].max
      else
        0
      end
    end

    # Takes a single monitoring reading of the current pause state.
    #
    # The configured clock is sampled exactly once and every field of the
    # returned {Reading} is derived from that same sample, so the observation
    # stays internally consistent even when the clock advances on every read.
    # The standalone query methods ({#paused?}, {#pause_duration} and
    # {#expired?}) continue to use the same clock for their own samples.
    #
    # Taking a reading never changes the pause state: it does not resume an
    # expired pause and it does not consume any exponential backoff attempts.
    #
    # @return [Reading]
    def reading
      # Sample the clock exactly once so the whole reading is consistent.
      now = @clock.now

      unless paused?
        return Reading.new(false, 0, false, nil)
      end

      deadline = ends_at
      elapsed = [now - @started_at, 0].max
      recovered = !deadline.nil? && now >= deadline

      Reading.new(true, elapsed, recovered, deadline)
    end

    # Whether the pause has expired.
    def expired?
      # We never expire the pause if timeout is nil.
      return false if @timeout.nil?

      # Have we passed the end of the pause duration?
      @clock.now >= ends_at
    end

    # Resets the pause state, ensuring that the next pause is not exponential.
    def reset!
      @pauses = 0
    end

    private

    def ends_at
      # A pause without a timeout can only be resumed manually, so it has no
      # recovery deadline.
      return nil if @timeout.nil?

      # Apply an exponential backoff to the timeout.
      backoff_factor = @exponential_backoff ? 2**(@pauses - 1) : 1
      timeout = backoff_factor * @timeout

      # If set, don't allow a timeout longer than max_timeout.
      timeout = @max_timeout if @max_timeout && timeout > @max_timeout

      @started_at + timeout
    end
  end
end
