# frozen_string_literal: true

module MaxMind
  class DB
    # @!visibility private
    #
    # ReadSource identifies the generation of the locked file that a physical
    # read came from. If another process replaces the database while a batch is
    # being read, later reads carry a different generation, so every returned
    # range can be attributed to a specific source.
    ReadSource = Struct.new(:generation, :size, :mtime_nsec, :identity, keyword_init: true) do
      def initialize(generation:, size:, mtime_nsec:, identity:)
        super
        freeze
      end

      def to_s
        "#{identity} generation #{generation} (size #{size}, mtime_nsec #{mtime_nsec})"
      end
    end

    # @!visibility private
    #
    # ReadResult is the per-request outcome of a coalesced batch read. A batch
    # never raises because one request runs past the end of the file: each
    # request gets its own result, and a failed one records the original
    # requested range and the number of bytes that were actually observed.
    class ReadResult
      def initialize(offset, size, data: nil, source: nil, observed_size: nil, error: nil)
        @offset = offset
        @size = size
        @data = data
        @source = source
        @observed_size = observed_size
        @error = error
        freeze
      end

      # The original requested offset and size. They are returned unchanged even
      # when the request could not be satisfied.
      attr_reader :offset, :size

      # The exact requested slice, or nil when the request failed. Zero-length
      # requests succeed and carry an empty binary string.
      attr_reader :data

      # The ReadSource of the physical read that supplied this slice, or nil for
      # a zero-length request that performed no I/O.
      attr_reader :source

      # How many bytes were available from the start of the requested range. It
      # equals the requested size on success and is reported on failure.
      attr_reader :observed_size

      # The InvalidDatabaseError describing why the original request failed, or
      # nil on success.
      attr_reader :error

      def success?
        @error.nil?
      end

      def failure?
        !success?
      end

      # The half-open [offset, offset + size) range that was originally
      # requested, including ranges that extend beyond the file.
      def range
        @offset...(@offset + @size)
      end
    end
  end
end
