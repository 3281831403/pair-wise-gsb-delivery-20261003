# frozen_string_literal: true
require 'mustermann/equality_map'

module Mustermann
  class Set
    class Cache
      PLACEHOLDER = Object.new.freeze

      def self.new(matcher) = defined?(ObjectSpace::WeakKeyMap) ? super : matcher

      def initialize(matcher)
        @matcher = matcher
        reset_cache
      end

      def add(pattern)
        @matcher.add(pattern)
        probe = Probe.new(pattern)
        probe.selective? ? invalidate(probe) : reset_cache
      end

      def match(string, all: false, peek: false)
        cache  = @match_cache[all][peek]
        unless cache.key?(string)
          result = @matcher.match(string, all: all, peek: peek) || PLACEHOLDER
          cache[string] = result
          @index[all][peek][string] = true
        end
        result = cache[string]
        return result unless result.equal? PLACEHOLDER
        all ? EMPTY_ARRAY : nil
      end

      def reset_cache
        @match_cache = {
          true => {
            true => ObjectSpace::WeakKeyMap.new,
            false => ObjectSpace::WeakKeyMap.new
          },
          false => {
            true => ObjectSpace::WeakKeyMap.new,
            false => ObjectSpace::WeakKeyMap.new
          }
        }
        @index = {
          true => {
            true => ObjectSpace::WeakMap.new,
            false => ObjectSpace::WeakMap.new
          },
          false => {
            true => ObjectSpace::WeakMap.new,
            false => ObjectSpace::WeakMap.new
          }
        }
      end

      def optimize! = @matcher.optimize!
      def track(...) = @matcher.track(...)

      private

      def invalidate(probe)
        @match_cache.each do |all, by_peek|
          by_peek.each do |peek, cache|
            index = @index[all][peek]
            index.keys.each do |key|
              next unless cache.key?(key)
              next unless probe.possible?(key, peek: peek)
              cache.delete(key)
              index.delete(key)
            end
          end
        end
      end

      # Decides whether a newly added pattern can reach a cached string. Static
      # literals that every match must contain give a conservative proof of
      # non-interference. If the pattern cannot be narrowed down, the cache falls
      # back to clearing all entries.
      class Probe
        BREAK = Object.new.freeze

        Run = Struct.new(:nodes, :at_start, :at_end, keyword_init: true)

        attr_reader :pattern, :filters

        def initialize(pattern)
          @pattern = pattern
          if pattern.respond_to?(:to_ast)
            @filters = static_filters
            @direct  = false
          else
            @filters = nil
            @direct  = pattern.respond_to?(:match)
          end
        end

        def selective? = !@filters.nil? || @direct

        def possible?(string, peek:)
          if @direct
            method = peek && pattern.respond_to?(:peek_match) ? :peek_match : :match
            return !!pattern.public_send(method, string)
          end

          @filters[peek].all? { |filter| filter.match?(string) }
        rescue StandardError
          true
        end

        private

        def static_filters
          runs = required_literals(@pattern.to_ast).select do |run|
            run.nodes.any? { |node| node.is_a?(AST::Node::Char) }
          end
          return if runs.empty? # General pattern: nothing to narrow down.

          compiler = @pattern.compiler.new
          options  = @pattern.options
          filters  = { false => [], true => [] }

          runs.each do |run|
            source = compiler.translate(run.nodes, **options)
            if run.at_start
              filters[false] << Regexp.new("\\A(?:#{source})")
              filters[true]  << Regexp.new("\\A(?:#{source})")
            end
            if run.at_end
              filters[false] << Regexp.new("(?:#{source})\\z")
            end
            unless run.at_start
              filters[false] << Regexp.new(source)
              filters[true]  << Regexp.new(source)
            end
          end

          filters
        rescue StandardError
          nil
        end

        def required_literals(node)
          elements = required_elements(node)
          runs     = []
          current  = []
          at_start = true

          flush = lambda do |at_end|
            return if current.empty?
            runs << Run.new(nodes: current, at_start: at_start, at_end: at_end)
            current  = []
            at_start = false
          end

          elements.each do |element|
            if element.equal? BREAK
              flush.call(false)
              at_start = false
            else
              current << element
            end
          end

          flush.call(true)
          runs
        end

        def required_elements(node)
          case node
          when Array then node.flat_map { |element| required_elements(element) }
          when AST::Node::Root, AST::Node::Group then required_elements(node.payload)
          when AST::Node::Char, AST::Node::Separator then [node]
          else [BREAK]
          end
        end
      end
    end

    private_constant :Cache
  end
end
