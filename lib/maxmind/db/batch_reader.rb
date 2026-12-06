# frozen_string_literal: true

require 'maxmind/db/errors'
require 'maxmind/db/read_result'

module MaxMind
  class DB
    # @!visibility private
    #
    # BatchReader coalesces several nearby read requests into a small number of
    # physical reads. Requests whose ranges overlap, touch, or sit no more than
    # +max_gap+ bytes apart are served by one read; requests separated by a
    # larger gap stay separate so that unrelated bytes are never pulled in just
    # to save a call.
    #
    # The underlying source is the single locked file handle. A request past
    # the end of that file fails individually instead of failing the whole
    # batch, and the missing bytes are never fetched from any other handle.
    class BatchReader
      # Two requests closer than or equal to this many bytes of gap share one
      # physical read. The tree and data-section access patterns in this format
      # touch records within a few bytes of each other, so 16 covers those
      # patterns without reading across meaningful gaps.
      DEFAULT_MAX_GAP = 16

      # +source+ must respond to +read_range(offset, size)+. It returns
      # +[data, source_info]+ where +data+ is exactly +size+ bytes and
      # +source_info+ is the ReadSource of the file generation read from.
      # +file_size+ is the size of the locked file the source reads from. It
      # keeps a request that crosses the end of the file from dragging later,
      # valid requests into the same failing physical read.
      def initialize(source, file_size, max_gap: DEFAULT_MAX_GAP)
        raise ArgumentError, 'max_gap must be a non-negative integer' unless
          max_gap.is_a?(Integer) && max_gap >= 0
        raise ArgumentError, 'file_size must be a non-negative integer' unless
          file_size.is_a?(Integer) && file_size >= 0

        @source = source
        @file_size = file_size
        @max_gap = max_gap
      end

      # Read each +[offset, size]+ pair. Results come back in the same order as
      # the requests, so callers do not have to sort them. A result is returned
      # for every request; out-of-range requests carry a failure rather than
      # raising.
      def read_many(requests)
        indexed = requests.each_with_index.map do |(offset, size), index|
          validate_request(offset, size)
          { index: index, offset: offset, size: size }
        end

        # Zero-length reads never touch the file. They keep their existing
        # representation, an empty binary string, even when they duplicate an
        # offset that another request reads.
        results = Array.new(indexed.length)
        indexed.each do |request|
          next unless request[:size] == 0

          results[request[:index]] =
            ReadResult.new(request[:offset], 0, data: ''.b, observed_size: 0)
        end

        groups = coalesce(indexed)

        groups.each do |group|
          serve_group(group, results)
        end

        results
      end

      private

      def validate_request(offset, size)
        return if offset.is_a?(Integer) && offset >= 0 &&
                  size.is_a?(Integer) && size >= 0

        raise ArgumentError, 'read requests must be non-negative offset and size integers'
      end

      # Sort only for grouping. Zero-length requests do not touch the file and
      # are kept out of every physical read.
      def coalesce(indexed)
        non_empty = indexed.reject { |request| request[:size] == 0 }
        sorted = non_empty.sort_by { |request| [request[:offset], request[:size]] }

        groups = []
        sorted.each do |request|
          current = groups.last
          request_end = request[:offset] + request[:size]
          if current && request[:offset] <= current[:end] + @max_gap
            current[:end] = request_end if request_end > current[:end]
            current[:requests] << request
          else
            groups << { start: request[:offset], end: request_end,
                        requests: [request] }
          end
        end
        groups
      end

      def serve_group(group, results)
        offset = group[:start]
        # Never issue a physical read beyond the locked file's end. Requests
        # whose ranges cross the boundary get exact slices where possible and
        # individual failures for the missing tail.
        physical_end = [group[:end], @file_size].min
        size = physical_end - offset

        data, source_info, read_error =
          if offset >= @file_size || size.zero?
            [nil, nil, eof_error]
          else
            read_physical(offset, size)
          end

        group[:requests].each do |request|
          results[request[:index]] =
            result_for(request, data, source_info, offset, read_error,
                       physical_end)
        end
      end

      def eof_error
        error = InvalidDatabaseError.new(
          'The MaxMind DB file contains bad data'
        )
        error.observed_size = 0
        error
      end

      def read_physical(offset, size)
        data, source_info = @source.read_range(offset, size)
        [data, source_info, nil]
      rescue InvalidDatabaseError => e
        # The locked file could not supply the merged range (for example, the
        # range starts at EOF). The error records how much was observed, which
        # is shared by every request that depended on this read. Only this
        # source is ever consulted; another open handle cannot fill the gap.
        [nil, nil, e]
      end

      def result_for(request, data, source_info, group_start, read_error,
                     physical_end)
        offset = request[:offset]
        size = request[:size]
        request_end = offset + size

        if read_error
          # observed_size from the failed physical read counts from the start
          # of the merged range. Each request only sees what was available from
          # its own offset onward.
          observed = (read_error.observed_size || 0) - (offset - group_start)
          observed = clamp_observed([observed, @file_size - offset].min)
          error = InvalidDatabaseError.new(read_error.message)
          error.observed_size = observed
          return failed_result(offset, size, observed, error)
        end

        if offset >= @file_size || request_end > @file_size
          observed = clamp_observed(physical_end - offset)
          error = InvalidDatabaseError.new(
            'The MaxMind DB file contains bad data'
          )
          error.observed_size = observed
          return failed_result(offset, size, observed, error)
        end

        slice_start = offset - group_start
        slice = data.byteslice(slice_start, size)

        ReadResult.new(offset, size, data: slice, source: source_info,
                                     observed_size: size)
      end

      def failed_result(offset, size, observed_size, error)
        ReadResult.new(offset, size, observed_size: observed_size, error: error)
      end

      def clamp_observed(value)
        value.negative? ? 0 : value
      end
    end
  end
end
