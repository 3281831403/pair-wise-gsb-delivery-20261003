# frozen_string_literal: true

module Semian
  module Simple
    class State # :nodoc:
      def initialize
        reset
      end

      attr_reader :value, :generation

      def open?
        value == :open
      end

      def closed?
        value == :closed
      end

      def half_open?
        value == :half_open
      end

      def open!
        advance { @value = :open }
      end

      def close!
        advance { @value = :closed }
      end

      def half_open!
        advance { @value = :half_open }
      end

      def reset
        @generation = 0
        @value = :closed
      end

      def destroy
        reset
      end

      private

      # Every committed state change gets a strictly increasing generation, so the
      # ordering of the platform's own transitions is observable even when several
      # transitions happen while an event is being delivered.
      def advance
        previous = @value
        yield
        @generation += 1 unless @value == previous
      end
    end
  end

  module ThreadSafe
    class State < Simple::State
      # These operations are already safe for a threaded environment since each
      # transition is a simple assignment paired with a single integer bump.
    end
  end
end
