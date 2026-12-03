# frozen_string_literal: true

module MemoryProfiler
  class Results
    # A Snapshot is an immutable capture of the allocated and retained
    # objects belonging to a single registered sample.
    #
    # Every dimension (grouped reports, string reports and the totals) reads
    # from the same two StatHash tables, and the derived reports are memoized
    # lazily on the snapshot itself. Pinning a snapshot through
    # {Results#view} keeps observing one consistent generation even while newer
    # samples are registered. When the last view of a generation goes away the
    # snapshot and its caches become unreachable together, without ever
    # copying the underlying Stats for a dimension or page.
    class Snapshot
      extend Queries
      include Queries

      attr_reader :top,
                  :total_allocated, :total_retained,
                  :total_allocated_memsize, :total_retained_memsize

      # Raw object tables. Shared by every dimension of this generation and
      # never copied per view.
      attr_reader :allocated, :retained

      def initialize(allocated, retained, top)
        @allocated = allocated
        @retained = retained
        @top = top

        @total_allocated = allocated.size
        @total_retained = retained.size
        @total_allocated_memsize = sum_memsize(allocated)
        @total_retained_memsize = sum_memsize(retained)

        @dimension_cache = { "allocated" => {}, "retained" => {} }
        @string_cache = {}
      end

      def strings_allocated
        @string_cache["allocated"] ||= string_report(@allocated, @top)
        copy_string_report(@string_cache["allocated"])
      end

      def strings_retained
        @string_cache["retained"] ||= string_report(@retained, @top)
        copy_string_report(@string_cache["retained"])
      end

      # Resolve one grouped dimension, memoizing the computation on this
      # generation. A defensive copy is returned so callers can sort or
      # rearrange their own display data without corrupting the observation
      # shared by every other reader of this snapshot.
      def dimension(type, metric, _name, stat_attribute)
        cache = @dimension_cache.fetch(type)
        key = "#{metric}:#{stat_attribute}"

        cache[key] ||=
          (type == "allocated" ? @allocated : @retained)
            .public_send("top_n_#{metric}", @top, stat_attribute)

        copy_dimension(cache[key])
      end

      private

      def sum_memsize(stat_hash)
        stat_hash.each_value.sum(&:memsize)
      end

      def copy_dimension(rows)
        rows.map do |row|
          value = row[:data]
          value = value.dup if value.is_a?(String) && !value.frozen?
          { data: value, count: row[:count] }
        end
      end

      def copy_string_report(groups)
        groups.map do |string, locations|
          [
            string.frozen? ? string : string.dup,
            locations.map { |location, count| [location.dup, count] }
          ]
        end
      end
    end
  end
end
