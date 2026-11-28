# frozen_string_literal: true

module SolidCache
  module Legacy
    # Describes a single cache value encoding that the current store may find
    # already persisted in the database while rolling out a new encoding.
    #
    # A format is identified by a signature (the leading bytes every value in
    # that encoding starts with) and decoded by a coder that understands it.
    # The coder must respond to +load(payload)+ and return an
    # +ActiveSupport::Cache::Entry+, mirroring +ActiveSupport::Cache::Coder+.
    class Format
      attr_reader :name, :signature, :coder

      # @param name [Symbol, String] label recorded when a legacy entry is read
      # @param signature [String] leading bytes marking a value as this format
      # @param coder [#load] object able to decode values in this format
      def initialize(name:, signature:, coder:)
        @name = name.to_sym
        @signature = signature.to_s.b
        @coder = coder

        if @signature.empty?
          raise ArgumentError, "A legacy format signature cannot be empty"
        end
      end

      # @return [Boolean] whether +payload+ was written in this format
      def match?(payload)
        payload.is_a?(String) && payload.start_with?(@signature)
      end

      # Decode a value previously written in this format.
      #
      # @return [ActiveSupport::Cache::Entry]
      # @raise [CorruptEntryError] if the payload cannot be decoded
      def load(payload, key: nil)
        coder.load(payload)
      rescue => error
        raise CorruptEntryError.new(
          "Could not decode legacy #{name.inspect} cache entry" \
          "#{key ? " for #{key.inspect}" : ""}: #{error.class}: #{error.message}",
          key: key
        )
      end
    end
  end
end