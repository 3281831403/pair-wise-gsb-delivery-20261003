# frozen_string_literal: true

module Yabeda
  # Growing-only counter
  class Counter < Metric
    # @overload increment(tags = {}, by: 1)
    #   Increment the counter for given set of tags by the given increment value
    #   @param tags Hash{Symbol=>#to_s} tags to identify the counter
    #   @param by [Integer] strictly positive increment value
    def increment(*args)
      tags, increment = self.class.resolve_increment_args(self, *args)
      all_tags = ::Yabeda::Tags.build(tags, group)
      value = increment_value(all_tags, by: increment)
      adapters.each_value do |adapter|
        adapter.perform_counter_increment!(self, all_tags, increment)
      end
      value
    end

    # Resolve the overloaded arguments of {#increment} and the symmetric
    # gauge increment/decrement entries.
    #
    # The +by+ key is overloaded: it is the reserved option of the
    # +increment(by: 5)+ shortcut and can also be a business label named +by+
    # declared on the metric. The metric's declared tags, the positional tags
    # slot and the explicit +by:+ option are combined to decide the meaning.
    # Resolution and validation finish before any adapter is notified, so an
    # invalid or ambiguous call never causes a partial update.
    #
    # @param metric [Yabeda::Metric, nil] metric the update is performed on
    # @param args [Array] raw arguments captured by the public update entry
    # @return [Array(Hash, Numeric)] resolved tags hash and increment value
    # @api private
    def self.resolve_increment_args(metric, *args)
      case args.size
      when 0 # increment()
        [EMPTY_TAGS, 1]
      when 1 # increment(by: 5), increment(tags) or increment(by: "label")
        resolve_single_argument(metric, args.first)
      when 2 # increment(tags, by: 5)
        resolve_two_arguments(args.first, args.last)
      else
        raise ArgumentError, "wrong number of arguments (given #{args.size}, expected 0..2)"
      end
    end

    # Legacy parser without metric context: the old shortcut semantics where a
    # lone +{by: value}+ hash is always the increment option.
    # @api private
    def self.parse_args(*args)
      resolve_increment_args(nil, *args)
    end

    def self.resolve_single_argument(metric, argument)
      return [EMPTY_TAGS, 1] if argument.nil?
      return [EMPTY_TAGS, validate_increment(argument)] if argument.is_a?(Numeric)
      raise ArgumentError, "tags must be a Hash of labels, got #{argument.class}" unless argument.is_a?(Hash)

      return [argument, 1] unless argument.key?(:by)

      resolve_lone_by_hash(metric, argument)
    end

    # A lone hash containing +:by+ is either the legacy increment shortcut or
    # a tag set carrying a business label named +by+; the metric declaration
    # together with the hash shape decides which one it is.
    def self.resolve_lone_by_hash(metric, hash)
      return [hash, 1] if by_tag_declared?(metric)
      return [EMPTY_TAGS, validate_increment(hash.fetch(:by))] if hash.size == 1

      raise ArgumentError, ambiguous_by_hash_message(hash)
    end

    def self.ambiguous_by_hash_message(hash)
      extra_keys = hash.keys.reject { |key| key == :by }.inspect
      "ambiguous increment arguments: hash mixes the reserved :by increment " \
        "option with extra tags #{extra_keys}; pass tags as the first positional " \
        "argument and the increment via by:"
    end

    def self.resolve_two_arguments(tags_argument, options_argument)
      tags = normalize_tags_argument(tags_argument)
      increment = extract_increment(options_argument)
      [tags, validate_increment(increment)]
    end

    def self.normalize_tags_argument(argument)
      return EMPTY_TAGS if argument.nil?
      raise ArgumentError, "tags must be a Hash of labels, got #{argument.class}" unless argument.is_a?(Hash)

      argument
    end

    def self.extract_increment(options)
      case options
      when Hash
        extract_increment_from_hash(options)
      when Numeric
        options
      else
        raise ArgumentError,
              "increment options must be a Hash with a :by key or a numeric value, " \
              "got #{options.class}"
      end
    end

    def self.extract_increment_from_hash(options)
      return options.fetch(:by) if options.key?(:by)
      return options.fetch("by") if options.key?("by")

      1
    end

    def self.by_tag_declared?(metric)
      metric.is_a?(Metric) && metric.tags.any? { |tag| tag.to_s == "by" }
    end

    def self.validate_increment(value)
      raise ArgumentError, "increment value must be numeric, got #{value.inspect}" unless value.is_a?(Numeric)

      value
    end
  end
end
