# frozen_string_literal: true

module Datadog
  class Statsd
    # Explicit, bounded outcome rules for the block-timing helpers
    # (#time and #distribution_time).
    #
    # The rules are strictly opt-in. When none of OPTION_KEYS is present in the
    # call options, the helpers keep their historical behaviour: the measured
    # duration is emitted on both the success and the failure path, and no
    # outcome tag is generated.
    #
    # An instance is built once per call, *before* the timed block runs, so
    # invalid rules raise +ArgumentError+ to the caller instead of surfacing
    # while an unrelated business exception is unwinding.
    #
    # Every category is either one of the two defaults or a label declared
    # through +:error_outcomes+, and must match CATEGORY_FORMAT. The failure
    # category is always derived from the business error, never from a failure
    # of the reporting path itself.
    class TimingOutcome
      OPTION_KEYS = [
        :outcome_tag,
        :error_outcomes,
        :default_error_outcome,
        :success_outcome,
        :measure_on_error,
      ].freeze

      CATEGORY_MAX_LENGTH = 64
      CATEGORY_FORMAT = /\A[A-Za-z0-9_.-]{1,#{CATEGORY_MAX_LENGTH}}\z/

      MEASURE_ON_ERROR_POLICIES = [:record, :skip].freeze

      # Returns nil when the caller did not ask for any explicit rule, which is
      # how the historical behaviour stays the default.
      def self.build(opts)
        return nil unless opts.is_a?(Hash)

        enabled = OPTION_KEYS.any? { |key| opts.key?(key) }
        enabled ? new(opts) : nil
      end

      def initialize(opts)
        @measure_on_error = opts.fetch(:measure_on_error, :record)
        unless MEASURE_ON_ERROR_POLICIES.include?(@measure_on_error)
          raise ArgumentError,
            "measure_on_error must be one of #{MEASURE_ON_ERROR_POLICIES.inspect}, " \
            "got #{@measure_on_error.inspect}"
        end

        @tag_key = validate_tag_key(opts[:outcome_tag])
        validate_tags!(opts[:tags]) if tagged?
        require_tag_key!(:error_outcomes, opts)
        require_tag_key!(:default_error_outcome, opts)
        require_tag_key!(:success_outcome, opts)

        @error_rules = build_error_rules(opts[:error_outcomes])
        @default_error_outcome = validate_label(
          opts.fetch(:default_error_outcome, DEFAULT_FAILURE_OUTCOME), 'default_error_outcome'
        )
        @success_outcome = validate_label(
          opts.fetch(:success_outcome, DEFAULT_SUCCESS_OUTCOME), 'success_outcome'
        )
      end

      # Whether the measurement is still emitted for a failed block. Unlike the
      # outcome tag this is independent of tagging: callers that only care about
      # successful runs can set +measure_on_error: :skip+ on its own.
      def measure_on_error?
        @measure_on_error == :record
      end

      # Whether an outcome tag key was configured. Without one, this object only
      # enforces the on-error policy and never decorates tags.
      def tagged?
        !@tag_key.nil?
      end

      # Bounded category for the given business error, or for a successful run
      # when +error+ is nil. Only declared labels can ever be produced.
      def category_for(error)
        return @success_outcome if error.nil?

        @error_rules.each do |matcher, category|
          return category if match?(matcher, error)
        end

        @default_error_outcome
      end

      # Options handed to #timing / #distribution for this measurement. The
      # rule keys are stripped so they never leak into the emitted stat, and the
      # outcome tag is only added when a category was actually claimed for this
      # exit (a nil category means "no outcome to report here").
      def emission_options(opts, category)
        options = opts.dup
        OPTION_KEYS.each { |key| options.delete(key) }

        return options if category.nil? || !tagged?

        options[:tags] = append_outcome_tag(opts[:tags], category)
        options
      end

      private

      def match?(matcher, error)
        if matcher.is_a?(Class)
          error.is_a?(matcher)
        else
          error.class.ancestors.any? { |ancestor| ancestor.name == matcher }
        end
      end

      # The outcome dimension is owned by these rules, so any caller-supplied tag
      # using the same key is dropped. Otherwise callers could inject arbitrary
      # values into the bounded category and defeat the bound.
      def append_outcome_tag(tags, category)
        pair = "#{@tag_key}:#{category}"
        prefix = "#{@tag_key}:"

        case tags
        when nil
          [pair]
        when Array
          tags.reject { |tag| tag.to_s.start_with?(prefix) } + [pair]
        when Hash
          tags.reject { |key, _| key.to_s == @tag_key }.merge(@tag_key => category)
        end
      end

      def validate_tag_key(tag_key)
        return nil if tag_key.nil?

        category_key = tag_key.to_s
        unless CATEGORY_FORMAT =~ category_key
          raise ArgumentError,
            "outcome_tag must be a bounded tag key matching #{CATEGORY_FORMAT.inspect}, " \
            "got #{tag_key.inspect}"
        end
        category_key
      end

      def validate_tags!(tags)
        return if tags.nil? || tags.is_a?(Array) || tags.is_a?(Hash)

        raise ArgumentError, 'tags must be an array of string tags or a Hash'
      end

      # Options that only shape the outcome tag make no sense without one; fail
      # loudly instead of silently dropping what the caller asked for.
      def require_tag_key!(option, opts)
        return if tagged? || !opts.key?(option)

        raise ArgumentError, "#{option} requires outcome_tag, otherwise the category cannot be reported"
      end

      def build_error_rules(rules)
        return [].freeze if rules.nil?

        raise ArgumentError, 'error_outcomes must be a Hash' unless rules.is_a?(Hash)

        rules.map do |matcher, category|
          [normalize_matcher(matcher), validate_label(category, 'error_outcomes')]
        end.freeze
      end

      def normalize_matcher(matcher)
        case matcher
        when Class
          matcher
        when String, Symbol
          name = matcher.to_s
          raise ArgumentError, 'error_outcomes class names cannot be empty' if name.empty?

          name
        else
          raise ArgumentError, 'error_outcomes keys must be exception classes or exception class names'
        end
      end

      def validate_label(label, option)
        unless label.is_a?(String) || label.is_a?(Symbol)
          raise ArgumentError, "#{option} values must be Strings or Symbols"
        end

        value = label.to_s
        unless CATEGORY_FORMAT =~ value
          raise ArgumentError,
            "#{option} values must be bounded categories matching #{CATEGORY_FORMAT.inspect}, " \
            "got #{label.inspect}"
        end
        value
      end
    end
  end
end
