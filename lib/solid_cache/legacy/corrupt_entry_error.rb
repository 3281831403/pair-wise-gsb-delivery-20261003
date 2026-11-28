# frozen_string_literal: true

module SolidCache
  module Legacy
    # Raised when a stored value carries a legacy format signature but cannot be
    # decoded. Unlike a missing entry (which simply returns +nil+), a corrupt
    # legacy entry is surfaced so the caller can tell the two situations apart.
    class CorruptEntryError < Error
      attr_reader :key

      def initialize(message = nil, key: nil)
        @key = key
        super(message || "Corrupt legacy cache entry#{key ? " for #{key.inspect}" : ""}")
      end
    end
  end
end