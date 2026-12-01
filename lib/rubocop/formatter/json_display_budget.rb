# frozen_string_literal: true

require 'set'

module RuboCop
  module Formatter
    # Resolves per-cop display budgets for `JSONFormatter` and selects the
    # offenses that fit them.
    #
    # A budget only narrows the entries embedded in the JSON report. The runner
    # still inspects every target file and derives the exit status from the
    # complete diagnostic set, so a budget of zero never hides a failure.
    #
    # The selection is made once per cop after the whole run has reported. All
    # of a cop's offenses are ordered by one total key built from values the
    # JSON report itself prints (reported path and 1-based location fields),
    # which makes the chosen prefix independent of parallel worker completion
    # and of the command-line file order. Ordering inside each file remains
    # the runner's original location order.
    #
    # The accepted spec is either a non-negative integer (a uniform budget for
    # every cop, with `0` embedding no entries) or a comma-separated list of
    # `CopName:COUNT` assignments, optionally with `default:COUNT` (or
    # `*:COUNT`) for cops without an explicit entry. A list without a default
    # leaves unmatched cops unlimited.
    #
    # @api private
    class JSONDisplayBudget
      DEFAULT_KEY = 'default'
      WILDCARD_KEY = '*'
      SEPARATOR = ','
      ASSIGNMENT = ':'
      NON_NEGATIVE_INTEGER = /\A\d+\z/.freeze

      # One offense considered for display. `id` is unique within the run and
      # `order_key` is the comparable, report-derived ordering key.
      Candidate = Struct.new(:id, :cop, :order_key, keyword_init: true)

      attr_reader :overrides, :default_limit

      def initialize(overrides = {}, default_limit = nil)
        @overrides = overrides.to_h.transform_keys(&:to_s)
        @default_limit = default_limit
      end

      # Builds a budget from a CLI value (`String`/`Integer`) or a formatter
      # options hash. Returns `nil` when no budget was requested so callers
      # keep the legacy full-output behavior.
      def self.coerce(value)
        return nil if value.nil? || value == false
        return value if value.is_a?(JSONDisplayBudget)

        case value
        when Integer then new({}, value)
        when Hash then from_hash(value)
        when String then parse(value)
        else raise ArgumentError, "Unsupported JSON display budget: #{value.inspect}"
        end
      end

      def self.from_hash(hash)
        overrides = {}
        default_limit = nil

        hash.each do |key, value|
          name = key.to_s
          limit = coerce_limit(value)
          if default_key?(name)
            default_limit = limit
          else
            overrides[name] = limit
          end
        end

        new(overrides, default_limit)
      end

      # Parses the CLI spec. Raises `ArgumentError` for malformed specs so the
      # option validator can turn it into a clean command-line error.
      def self.parse(spec)
        text = spec.to_s.strip
        raise ArgumentError, 'JSON display budget must not be empty' if text.empty?

        return new({}, text.to_i) if NON_NEGATIVE_INTEGER.match?(text)

        overrides = {}
        default_limit = nil

        text.split(SEPARATOR).each do |assignment|
          name, count = parse_entry(assignment)
          if default_key?(name)
            default_limit = count
          else
            overrides[name] = count
          end
        end

        new(overrides, default_limit)
      end

      def self.parse_entry(assignment)
        name, count = assignment.split(ASSIGNMENT, 2).map(&:strip)
        unless name && !name.empty? && count && NON_NEGATIVE_INTEGER.match?(count)
          raise ArgumentError,
                "Invalid JSON display budget entry #{assignment.inspect}; " \
                'expected CopName:COUNT with a non-negative integer'
        end

        [name, count.to_i]
      end

      def self.coerce_limit(value)
        case value
        when nil then nil
        when Integer then validate_limit(value)
        when String then parse_count(value)
        else raise ArgumentError, "Invalid budget count #{value.inspect}"
        end
      end

      def self.parse_count(value)
        stripped = value.strip
        unless NON_NEGATIVE_INTEGER.match?(stripped)
          raise ArgumentError,
                "Invalid budget count #{value.inspect}"
        end

        stripped.to_i
      end

      def self.validate_limit(value)
        raise ArgumentError, "Budget count must be non-negative, got #{value}" if value.negative?

        value
      end

      def self.default_key?(name)
        [DEFAULT_KEY, WILDCARD_KEY].include?(name)
      end

      # The budget for `cop_name`. Explicit entries match the qualified name
      # (`Layout/TrailingWhitespace`), its short form (`TrailingWhitespace`)
      # or a matching `Department/ShortName` suffix; otherwise the default
      # applies. `nil` means the cop is unlimited.
      def limit_for(cop_name)
        override = override_for(cop_name)
        return override unless override.nil?

        @default_limit
      end

      def override_for(cop_name)
        return @overrides[cop_name] if @overrides.key?(cop_name)

        short_name = cop_name.split('/').last
        return @overrides[short_name] if @overrides.key?(short_name)

        suffix = "/#{short_name}"
        @overrides.find { |key, _limit| key.end_with?(suffix) }&.last
      end

      # The configuration as reported in the JSON, with the default under its
      # reserved key. An explicit default of `0` is reported as `0`; a missing
      # default (unlimited unmatched cops) is omitted.
      def to_h
        result = @overrides.dup
        result[DEFAULT_KEY] = @default_limit unless @default_limit.nil?
        result
      end

      # Selects the displayed candidates for every cop.
      #
      # @param candidates [Array<Candidate>] all offenses of the run
      # @return [Hash] `{ selected: Set<Array>, per_cop: Hash }` where
      #   `per_cop[cop]` holds `budget`, `total`, `shown` and `unshown`.
      def select(candidates)
        grouped = candidates.group_by(&:cop)
        selected = Set.new
        per_cop = {}

        grouped.sort.each do |cop, cop_candidates|
          per_cop[cop] = select_cop(cop, cop_candidates, selected)
        end

        { selected: selected, per_cop: per_cop }
      end

      def select_cop(cop, cop_candidates, selected)
        ordered = cop_candidates.sort_by(&:order_key)
        limit = limit_for(cop)
        shown = limit.nil? ? ordered.size : [limit, ordered.size].min
        ordered.first(shown).each { |candidate| selected.add(candidate.id) }

        {
          budget: limit,
          total: ordered.size,
          shown: shown,
          unshown: ordered.size - shown
        }
      end

      # The total order used for one cop across files. It is built only from
      # values the JSON report prints, so a consumer can recompute the same
      # prefix from the complete report. File-local ordering stays the
      # runner's location order; this key only resolves precedence between
      # files.
      def self.order_key(path, offense)
        [
          path.to_s,
          offense.line,
          offense.real_column,
          offense.last_line,
          offense.real_last_column,
          offense.location.length
        ]
      end
    end
  end
end
