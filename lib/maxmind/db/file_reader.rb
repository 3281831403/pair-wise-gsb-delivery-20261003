# frozen_string_literal: true

require 'maxmind/db/batch_reader'
require 'maxmind/db/errors'
require 'maxmind/db/read_result'

module MaxMind
  class DB
    # @!visibility private
    class FileReader
      if ::File.method_defined?(:pread)
        PReadFile = ::File
      else
        # For Windows support
        class PReadFile
          def initialize(filename, mode)
            @mutex = Mutex.new
            @file = File.new(filename, mode)
          end

          def size
            @file.size
          end

          def close
            @file.close
          end

          def pread(size, offset)
            @mutex.synchronize do
              @file.seek(offset, IO::SEEK_SET)
              @file.read(size)
            end
          end

          def stat
            @file.stat
          end
        end
      end

      # LockedFile owns the only handle used for reads. Every physical read is
      # paired with the file's current generation, so a result can always say
      # which version of the file its bytes came from if the file is replaced
      # mid-batch.
      class LockedFile
        def initialize(handle, filename)
          @handle = handle
          @filename = filename
          @mutex = Mutex.new
          @generation = 0
          @signature = current_signature
        end

        attr_reader :generation

        def size
          @handle.size
        end

        def close
          @handle.close
        end

        # Return exactly +size+ bytes at +offset+ together with the
        # ReadSource they came from. A short read raises
        # InvalidDatabaseError with observed_size set to the bytes that were
        # available. No other handle or reopened file is consulted.
        def read_range(offset, size)
          @mutex.synchronize do
            source = source_locked
            observed = 0
            begin
              buf = @handle.pread(size, offset)
            rescue EOFError
              buf = nil
            end

            observed = buf.bytesize unless buf.nil?
            raise_short_read(observed) if buf.nil? || buf.bytesize != size

            [buf, source]
          end
        end

        private

        def raise_short_read(observed_size)
          error = InvalidDatabaseError.new(
            'The MaxMind DB file contains bad data'
          )
          error.observed_size = observed_size
          raise error
        end

        def source_locked
          signature = current_signature
          if signature != @signature
            @signature = signature
            @generation += 1
          end

          stat = @handle.stat
          ReadSource.new(
            generation: @generation,
            size: stat.size,
            mtime_nsec: mtime_nsec(stat),
            identity: @filename,
          )
        end

        def current_signature
          stat = @handle.stat
          [stat.size, mtime_nsec(stat)]
        end

        # Windows File::Stat has no mtime_nsec, so derive nanoseconds from the
        # Time object everywhere.
        def mtime_nsec(stat)
          stat.mtime.to_i * 1_000_000_000 + stat.mtime.nsec
        end
      end

      def initialize(filename)
        @filename = filename
        @locked = LockedFile.new(PReadFile.new(filename, 'rb'), filename)
        @size = @locked.size
      end

      attr_reader :size

      def close
        @locked.close
      end

      # Return the byte at +offset+ as an Integer.
      def getbyte(offset)
        read(offset, 1).ord
      end

      def read(offset, size)
        return ''.b if size == 0

        buf, = @locked.read_range(offset, size)
        buf
      end

      # Coalesce a batch of +[offset, size]+ requests into the fewest physical
      # reads allowed by +max_gap+. Each request gets its own ReadResult in the
      # original order. A request past the end of this locked file fails on its
      # own while the rest of the batch still returns accurate slices.
      def read_many(requests, max_gap: BatchReader::DEFAULT_MAX_GAP)
        BatchReader.new(@locked, @size, max_gap: max_gap).read_many(requests)
      end
    end
  end
end
