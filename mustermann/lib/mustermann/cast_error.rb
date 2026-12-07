# frozen_string_literal: true
require 'mustermann/error'

module Mustermann
  # Raised when casting values for an {Expander} leads to an ambiguous result.
  #
  # This happens when two or more of the original key/value pairs are cast to
  # the same key, but the cast results do not agree on a single value. The error
  # keeps the original values around and reports which sources disagreed, which
  # key they were cast to, and which of the cast entries actually correspond to
  # captures of the pattern being expanded.
  #
  # @example
  #   expander = Mustermann::Expander.new('/resources/:id')
  #   expander.cast(:old)   { |_key, value| { id: value } }
  #   expander.cast(:fresh) { |_key, value| { id: value } }
  #
  #   begin
  #     expander.expand(old: 1, fresh: 2)
  #   rescue Mustermann::CastError => error
  #     error.key            # => :id
  #     error.sources        # => { old: 1, fresh: 2 }
  #     error.values         # => { old: 1, fresh: 2 }
  #     error.original_values # => { old: 1, fresh: 2 }
  #   end
  class CastError < ExpandError
    # @return [Symbol] the key the conflicting entries were cast to
    attr_reader :key

    # @return [Hash{Symbol => Object}] the original key/value pairs that were cast to {#key}
    attr_reader :sources

    # @return [Hash{Symbol => Object}] the conflicting cast values, keyed by their source
    alias_method :values, :sources

    # @return [Hash] the full, uncast values hash passed to the expander
    attr_reader :original_values

    # @return [Array<Symbol>] keys of cast entries that match a capture of the expanded pattern
    attr_reader :used_keys

    # @!visibility private
    def initialize(key, sources, original_values, used_keys)
      @key             = key
      @sources         = sources
      @original_values = original_values
      @used_keys       = used_keys
      super(build_message)
    end

    # @return [Boolean] whether the conflicting key is a capture of the pattern being expanded
    def used?
      used_keys.include?(key)
    end

    private

    def build_message
      details = sources.map { |source, value| "%p cast to %p with %p" % [source, key, value] }.join(", ")
      "%s; original values: %p; used for pattern: %p" % [details, original_values, used_keys]
    end
  end
end
