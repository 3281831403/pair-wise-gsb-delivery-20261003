require "time"

module Honeybadger
  module Breadcrumbs
    class Breadcrumb
      # Raw breadcrumb data structure
      #
      attr_reader :category, :timestamp
      attr_accessor :message, :metadata, :active

      include Comparable

      def initialize(category: "custom", message: nil, metadata: {})
        @active = true
        @timestamp = Time.now.utc

        @category = category
        @message = message
        @metadata = metadata.is_a?(Hash) ? metadata : {}
      end

      def to_h
        {
          category: category,
          message: message,
          metadata: metadata,
          timestamp: timestamp.iso8601(3)
        }
      end

      def <=>(other)
        to_h <=> other.to_h
      end

      # Returns an immutable snapshot of the breadcrumb as it exists now.
      #
      # The metadata Hash is duplicated so later mutation of the caller's
      # object (or of this breadcrumb's flags) can never change a snapshot
      # already handed to a fixed read point.
      #
      # @return [Breadcrumb] a frozen, detached copy
      def snapshot
        copy = self.class.new(
          category: category,
          message: message,
          metadata: deep_dup(metadata)
        )
        copy.instance_variable_set(:@timestamp, timestamp)
        copy.instance_variable_set(:@active, active?)
        copy.freeze
      end

      # Is the Breadcrumb active or not. Inactive Breadcrumbs not be included
      # with any outgoing payloads.
      #
      # @return [Boolean]
      def active?
        @active
      end

      # Sets the breadcrumb to inactive
      #
      # @return self
      def ignore!
        @active = false
        self
      end

      private

      def deep_dup(value)
        case value
        when Hash
          value.each_with_object({}) { |(key, val), memo| memo[key] = deep_dup(val) }
        when Array
          value.map { |item| deep_dup(item) }
        else
          value
        end
      end
    end
  end
end
