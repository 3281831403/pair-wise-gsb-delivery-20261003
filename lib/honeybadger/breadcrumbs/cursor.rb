module Honeybadger
  module Breadcrumbs
    # A fixed read point (cursor) over a {RingBuffer}.
    #
    # A cursor is created against a specific position (sequence) and
    # generation of the buffer. It lets a reader reconstruct the window as it
    # existed when the cursor was taken, even after the live buffer has scrolled
    # entries out of its rolling window, while sharing the underlying storage
    # instead of copying the whole buffer per consumer.
    #
    # Entries that have scrolled out of the live window are served from the
    # buffer's shared archive. Calling {#release} stops a cursor from pinning
    # any archived entries so the buffer can reclaim them.
    class Cursor
      # The buffer window was cleared after this cursor was taken.
      RESET = :reset

      # The starting position scrolled out of the window without an explicit
      # clear (normal head eviction).
      GAP = :gap

      # The starting position is still reachable from the current window.
      CURRENT = :current

      attr_reader :generation, :sequence

      # @api private
      def initialize(buffer, generation:, sequence:)
        @ring_buffer = buffer
        @generation = generation
        @sequence = sequence
        @released = false
      end

      # Whether this cursor still matches the buffer's current generation.
      #
      # @return [Boolean]
      def current_generation?
        !released? && @ring_buffer.generation == @generation
      end

      # Whether the starting position has scrolled out of the rolling window.
      #
      # @return [Boolean]
      def gap?
        status == GAP
      end

      # Whether an explicit clear started a newer generation than this cursor.
      #
      # @return [Boolean]
      def reset?
        status == RESET
      end

      # Reads the window reachable from this read point.
      #
      # @return [Array] entries from the starting position onward, including
      #   archived entries that have since scrolled out of the live window
      def read
        @ring_buffer.read_cursor(self)
      end

      # Current relationship between this read point and the live window.
      #
      # @return [Symbol] one of RESET, GAP, or CURRENT
      def status
        return RESET if released? || @ring_buffer.generation != @generation
        return GAP if @sequence < @ring_buffer.window_start

        CURRENT
      end

      # Stop pinning archived entries for this read point.
      #
      # @return [void]
      def release
        return if released?

        @released = true
        @ring_buffer.release_cursor(self)
      end

      # @return [Boolean]
      def released?
        @released
      end

      private

      # @api private
      attr_reader :ring_buffer
    end
  end
end
