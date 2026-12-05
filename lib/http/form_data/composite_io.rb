# frozen_string_literal: true

require "stringio"

module HTTP
  module FormData
    # Provides IO interface across multiple IO objects.
    class CompositeIO
      # Raised when a logical position cannot be saved or restored because at
      # least one of the component IOs does not support positioning.
      class CheckpointError < StandardError; end

      # Immutable snapshot of the logical read position of a {CompositeIO}.
      #
      # It borrows (and never closes) the component IOs, remembering the
      # physical position of every one of them along with the active cursor.
      class Checkpoint
        # @return [Array<IO>] component IOs borrowed from the {CompositeIO}
        attr_reader :ios

        # @return [Integer] index of the component IO to read from next
        attr_reader :index

        # @return [Array<Integer>] physical position recorded for each IO
        attr_reader :positions

        # @api private
        # @param [Array<IO>] ios component IOs, borrowed (never closed)
        # @param [Array<Integer>] positions physical position of every IO
        # @param [Integer] index active component cursor
        def initialize(ios, positions, index)
          @ios       = ios
          @positions = positions
          @index     = index
          freeze
        end

        # Restores every borrowed IO to its recorded position
        #
        # @api private
        # @return [void]
        def apply
          @ios.each_with_index { |io, idx| io.seek(@positions.fetch(idx)) }
        end
      end

      # Creates a new CompositeIO from an array of IOs
      #
      # @example
      #   CompositeIO.new([StringIO.new("hello"), StringIO.new(" world")])
      #
      # @api public
      # @param [Array<IO>] ios Array of IO objects
      def initialize(ios)
        @index = 0
        @ios   = ios.map do |io|
          if io.is_a?(String)
            StringIO.new(io)
          elsif io.respond_to?(:read)
            io
          else
            raise ArgumentError,
                  "#{io.inspect} is neither a String nor an IO object"
          end
        end
      end

      # Reads and returns content across multiple IO objects
      #
      # @example
      #   composite_io.read     # => "hello world"
      #   composite_io.read(5)  # => "hello"
      #
      # @api public
      # @param [Integer] length Number of bytes to retrieve
      # @param [String] outbuf String to be replaced with retrieved data
      # @return [String, nil]
      def read(length = nil, outbuf = nil)
        data   = outbuf.clear.force_encoding(Encoding::BINARY) if outbuf
        data ||= "".b

        read_chunks(length) { |chunk| data << chunk }

        data unless length && data.empty?
      end

      # Returns sum of all IO sizes
      #
      # @example
      #   composite_io.size # => 11
      #
      # @api public
      # @return [Integer]
      def size
        @size ||= @ios.sum(&:size)
      end

      # Rewinds all IO objects and resets cursor
      #
      # @example
      #   composite_io.rewind
      #
      # @api public
      # @return [void]
      def rewind
        @ios.each(&:rewind)
        @index = 0
      end

      # Captures the current logical read position across all component IOs
      #
      # Unlike {#rewind}, which moves every component back to its physical
      # beginning, a checkpoint remembers the actual position of each IO, so
      # restoring it resumes exactly where the body was reading even after a
      # component boundary has been crossed.
      #
      # @example
      #   checkpoint = composite_io.checkpoint
      #   composite_io.read
      #   composite_io.restore(checkpoint)
      #
      # @api public
      # @raise [CheckpointError] when a component IO cannot be positioned
      # @return [Checkpoint]
      def checkpoint
        ensure_restorable!

        positions = @ios.map do |io|
          io.tell
        rescue StandardError => cause
          raise CheckpointError, position_error_message(io), cause: cause
        end

        Checkpoint.new(@ios, positions, @index)
      end

      # Restores a logical read position previously captured by {#checkpoint}
      #
      # The restore is atomic: every component is validated before any of
      # them is moved, so a failure never leaves the body half-restored.
      # Borrowed component IOs are repositioned but never closed.
      #
      # @example
      #   checkpoint = composite_io.checkpoint
      #   composite_io.restore(checkpoint)
      #
      # @api public
      # @param [Checkpoint] checkpoint checkpoint returned by {#checkpoint}
      # @raise [CheckpointError] when restore is unavailable or the
      #   checkpoint belongs to another {CompositeIO}
      # @return [void]
      def restore(checkpoint)
        unless checkpoint.is_a?(Checkpoint) && checkpoint.ios.equal?(@ios)
          raise CheckpointError, "checkpoint does not belong to this CompositeIO"
        end

        ensure_restorable!

        checkpoint.apply
        @index = checkpoint.index
      end

      private

      # Raises unless every component IO supports saving and restoring a
      # physical position (`#tell` and `#seek`).
      #
      # @api private
      # @raise [CheckpointError] identifying the unsupported component
      # @return [void]
      def ensure_restorable!
        unsupported = @ios.find { |io| !restorable?(io) }

        raise CheckpointError, position_error_message(unsupported) if unsupported
      end

      # @api private
      # @param [IO] io
      # @return [Boolean]
      def restorable?(io)
        io.respond_to?(:tell) && io.respond_to?(:seek)
      end

      # @api private
      # @param [IO] io
      # @return [String]
      def position_error_message(io)
        index = @ios.index(io)
        "component IO at index #{index} (#{io.inspect}) does not support " \
          "positioning: it must respond to both #tell and #seek"
      end

      # Yields chunks with total length up to `length`
      #
      # @api private
      # @return [void]
      def read_chunks(length)
        while (chunk = readpartial(length))
          yield chunk.force_encoding(Encoding::BINARY)

          next if length.nil?

          remaining = length - chunk.bytesize
          break if remaining.zero?

          length = remaining
        end
      end

      # Reads chunk from current IO with length up to `max_length`
      #
      # @api private
      # @return [String, nil]
      def readpartial(max_length)
        while (io = @ios.at(@index))
          chunk = io.read(max_length)

          return chunk if chunk && !chunk.empty?

          @index += 1
        end
      end
    end
  end
end
