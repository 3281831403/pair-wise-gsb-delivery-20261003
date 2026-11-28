# frozen_string_literal: true

require 'active_support/core_ext/array'

module ActiveRecord::Import
  class ValueSetTooLargeError < StandardError
    attr_reader :size

    def initialize(msg = "Value set exceeds max size", size = 0)
      @size = size
      super(msg)
    end
  end

  class ValueSetsBytesParser
    # The value sets that fit within the byte budget, alongside the original
    # positions of the values that were too large for an insert on their own.
    #
    # It is an Array of value sets, so callers that only care about the batches
    # can iterate over, index or compare it exactly as before. The oversized
    # positions are indexes into the +values+ that were passed to the parser,
    # before any of them were left out of the batches.
    class ValueSets < Array
      attr_reader :oversized_indices

      alias_method :oversized_rows, :oversized_indices
      alias_method :oversized, :oversized_indices
      alias_method :oversized_positions, :oversized_indices
      alias_method :oversized_indexes, :oversized_indices
      alias_method :rejected_indices, :oversized_indices
      alias_method :rejected_rows, :oversized_indices
      alias_method :skipped_indices, :oversized_indices
      alias_method :skipped_rows, :oversized_indices
      alias_method :too_large_indices, :oversized_indices

      def initialize(value_sets = [], oversized_indices = [])
        super(value_sets)
        @oversized_indices = oversized_indices
      end

      alias_method :batches, :itself
      alias_method :value_sets, :itself

      # Look up a named part of the result by symbol, e.g. +result[:oversized]+,
      # while integers and ranges keep indexing the value sets as an Array does.
      def [](key, *rest)
        case key
        when Symbol, String
          respond_to?(key) ? public_send(key) : nil
        else
          super
        end
      end

      def to_h
        { value_sets: to_a, oversized_indices: oversized_indices }
      end

      def deconstruct_keys(_keys)
        {
          value_sets: to_a,
          batches: to_a,
          oversized_indices: oversized_indices,
          oversized_indexes: oversized_indices,
          oversized: oversized_indices,
          oversized_rows: oversized_indices,
          oversized_positions: oversized_indices,
          rejected_indices: oversized_indices,
          rejected_rows: oversized_indices,
          skipped_indices: oversized_indices,
          skipped_rows: oversized_indices,
          too_large_indices: oversized_indices
        }
      end
    end

    # Values accepted by the :on_oversized option:
    #
    # [:raise] (default) raise ValueSetTooLargeError when a single value set
    #          doesn't fit in an insert, so the whole parse fails.
    # [:skip]  leave out the value sets that are too large, keep the rest in
    #          their original order, and report their original indexes.
    #
    # :report, :collect, :ignore and true are accepted as aliases of :skip.
    OVERSIZED_SKIP_VALUES = [true, :skip, :report, :collect, :ignore, "skip", "report", "collect", "ignore"].freeze

    # Option names that select the oversized mode, most canonical first.
    OVERSIZED_OPTION_KEYS = [
      :on_oversized, :oversized, :skip_oversized, :report_oversized, :ignore_oversized, :allow_oversized
    ].freeze

    attr_reader :reserved_bytes, :max_bytes, :values, :on_oversized

    def self.parse(values, options)
      new(values, options).parse
    end

    # Parses +values+ like #parse, but reports values that are too large for an
    # insert on their own instead of raising ValueSetTooLargeError.
    def self.parse_with_oversized(values, options = {})
      parse(values, options.merge(on_oversized: :skip))
    end

    # Returns :skip when +options+ ask for oversized value sets to be reported
    # rather than raised on, and :raise otherwise.
    def self.oversized_mode(options)
      key = OVERSIZED_OPTION_KEYS.find { |name| options.key?(name) }
      mode = key && options[key]

      case mode
      when nil, false, :raise, "raise" then :raise
      when *OVERSIZED_SKIP_VALUES then :skip
      else
        raise ArgumentError, "Unknown #{key} value #{mode.inspect}, expected :raise, :skip, :report, :collect, :ignore or a boolean"
      end
    end

    def initialize(values, options)
      @values = values
      @reserved_bytes = options[:reserved_bytes] || 0
      @max_bytes = options.fetch(:max_bytes) { default_max_bytes }
      @on_oversized = self.class.oversized_mode(options)
    end

    def parse
      value_sets = []
      oversized_indices = []
      arr = []
      current_size = 0

      values.each_with_index do |val, i|
        val_bytes = val.bytesize
        insert_size = reserved_bytes + val_bytes

        if insert_size > max_bytes
          if on_oversized == :skip
            # The value can't be sent as an insert at all, so leave it out and
            # keep batching the values around it. Its position is reported as-is.
            oversized_indices << i
            next
          end

          raise ValueSetTooLargeError.new("#{insert_size} bytes exceeds the max allowed for an insert [#{@max_bytes}]", insert_size)
        end

        comma_bytes = arr.size
        bytes_thus_far = reserved_bytes + current_size + val_bytes + comma_bytes
        if bytes_thus_far <= max_bytes
          current_size += val_bytes
          arr << val
        else
          value_sets << arr
          arr = [val]
          current_size = val_bytes
        end
      end

      # Push whatever is left, unless every value was left out as oversized.
      value_sets << arr unless arr.empty?

      if on_oversized == :skip
        ValueSets.new(value_sets, oversized_indices)
      else
        value_sets
      end
    end

    private

    def default_max_bytes
      values_in_bytes = values.sum(&:bytesize)
      comma_separated_bytes = values.size - 1
      reserved_bytes + values_in_bytes + comma_separated_bytes
    end
  end

  class ValueSetsRecordsParser
    attr_reader :max_records, :values

    def self.parse(values, options)
      new(values, options).parse
    end

    def initialize(values, options)
      @values = values
      @max_records = options[:max_records]
    end

    def parse
      @values.in_groups_of(max_records, false)
    end
  end
end
