module RSpec
  module Core
    # @private
    #
    # Decides whether and how many times a failed example gets retried.
    # A policy is built from the global configuration and the example's own
    # metadata, so individual examples (or whole groups) can override the
    # suite wide defaults.
    class Retry
      # @return [Integer] how many extra attempts may be made after the first.
      attr_reader :max_attempts

      # @return [Array<Class, Symbol, Proc>] the configured retry conditions.
      attr_reader :retryable_failures

      # Builds a policy for the provided example, taking metadata overrides
      # into account.
      #
      # @param example [RSpec::Core::Example] the example about to run.
      # @param configuration [RSpec::Core::Configuration] global configuration.
      # @return [Retry]
      def self.for(example, configuration)
        metadata = example.metadata

        retries = if metadata.key?(:retry)
                    metadata[:retry]
                  elsif metadata.key?(:retries)
                    metadata[:retries]
                  else
                    configuration.retry_count
                  end

        failures = metadata.key?(:retryable_failure) ? metadata[:retryable_failure] : configuration.retryable_failures

        new(retries.to_i, failures)
      end

      # @param max_attempts [Integer] number of additional attempts allowed.
      # @param retryable_failures [Array, Class, Symbol, Proc, nil] conditions
      #   describing which failures may be retried.
      def initialize(max_attempts, retryable_failures=nil)
        @max_attempts = max_attempts
        @retryable_failures = Array(retryable_failures).flatten
      end

      # @return [Boolean] whether any retry attempts are configured at all.
      def enabled?
        max_attempts > 0
      end

      # @param attempt [Integer] the attempt that just finished (1 based).
      # @return [Boolean] whether another attempt should be made.
      def attempt_allowed?(attempt)
        enabled? && attempt <= max_attempts
      end

      # Determines whether the failure recorded for an attempt qualifies for a
      # retry. With no conditions configured every ordinary failure is
      # retried; otherwise the failure must match one of the conditions.
      #
      # @param exception [Exception, nil] the failure raised by the attempt.
      # @return [Boolean]
      def retryable?(exception)
        return false unless exception
        return true if retryable_failures.empty?

        retryable_failures.any? { |condition| matches?(condition, exception) }
      end

    private

      def matches?(condition, exception)
        case condition
        when Module then condition === exception
        when Symbol then exception.respond_to?(condition) && exception.__send__(condition)
        when Proc then condition.call(exception)
        else false
        end
      end
    end
  end
end
