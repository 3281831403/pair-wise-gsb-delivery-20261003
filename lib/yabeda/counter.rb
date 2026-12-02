# frozen_string_literal: true

module Yabeda
  # Growing-only counter
  class Counter < Metric
    # Returned to the caller when an increment is rejected because accepting its label set would
    # exceed the configured +series_limit+. Nothing is stored and no adapter is notified.
    class RejectedIncrement
      attr_reader :tags, :series_limit

      # @param tags [Hash] the fully resolved labels of the rejected series
      # @param series_limit [Integer] the configured maximum number of series
      def initialize(tags, series_limit)
        @tags = tags
        @series_limit = series_limit
        freeze
      end

      # @return [Boolean] always +false+, use it to distinguish rejected increments from values
      def accepted?
        false
      end

      # @return [Boolean] always +true+
      def rejected?
        true
      end
    end

    # @overload increment(tags = {}, by: 1)
    #   Increment the counter for given set of tags by the given increment value
    #   @param tags Hash{Symbol=>#to_s} tags to identify the counter
    #   @param by [Integer] strictly positive increment value
    #   @return [Object] the new counter value, or a {RejectedIncrement} when a new series is
    #     rejected due to the configured +series_limit+
    def increment(*args)
      tags, by = self.class.parse_args(*args)
      all_tags = ::Yabeda::Tags.build(tags, group)
      return RejectedIncrement.new(all_tags, series_limit) unless register_series(all_tags)

      value = increment_value(all_tags, by: by)
      adapters.each_value do |adapter|
        adapter.perform_counter_increment!(self, all_tags, by)
      end
      value
    end

    # @api private
    # rubocop:disable Metrics/MethodLength
    def self.parse_args(*args)
      case args.size
      when 0 # increment()
        [EMPTY_TAGS, 1]
      when 1 # increment(by: 5) or increment(tags)
        if args[0].key?(:by)
          [EMPTY_TAGS, args.fetch(:by)]
        else
          [args[0], 1]
        end
      when 2 # increment(tags, by: 5)
        [args[0], args[1].fetch(:by, 1)]
      else
        raise ArgumentError, "wrong number of arguments (given #{args.size}, expected 0..2)"
      end
    end
    # rubocop:enable Metrics/MethodLength
  end
end
