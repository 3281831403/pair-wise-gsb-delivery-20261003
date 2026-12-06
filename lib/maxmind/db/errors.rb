# frozen_string_literal: true

module MaxMind
  class DB
    # An InvalidDatabaseError means the {MaxMind
    # DB}[https://maxmind.github.io/MaxMind-DB/] file is corrupt or invalid.
    class InvalidDatabaseError < RuntimeError
      # The offset at which a failed read started, when the reader knows it.
      attr_reader :offset

      # The number of bytes a failed read requested, when the reader knows it.
      attr_reader :length

      # The number of bytes available at +offset+ in the source, when known.
      attr_reader :available

      def initialize(message = nil, offset: nil, length: nil, available: nil)
        super(message)
        @offset = offset
        @length = length
        @available = available
      end
    end

    # A SelectionError reports a selected field that cannot be read in full.
    # It is an InvalidDatabaseError so callers that handle corrupt databases
    # continue to work, and it also carries the selected path and the physical
    # boundary of the failed read when the reader can provide them.
    class SelectionError < InvalidDatabaseError
      attr_reader :path, :reason, :boundary

      def initialize(message = nil, path: nil, offset: nil, length: nil,
                     available: nil, reason: nil, boundary: nil)
        super(message, offset: offset, length: length, available: available)
        @path = path
        @reason = reason
        @boundary = boundary
      end

      def start
        offset
      end

      def size
        length
      end
    end

    # A convenient name for code that treats a selected read that crosses the
    # source boundary separately.
    BoundaryError = SelectionError
  end
end
