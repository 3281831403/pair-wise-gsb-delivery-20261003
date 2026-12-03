require "capistrano/proc_helpers"

module Capistrano
  class Configuration
    # A Preview is an isolated, read-oriented view over a Variables
    # collection. It lets a tool evaluate the same lazy (block-based)
    # configuration the real deploy would use, but with simulated inputs and
    # without consuming the inputs that belong to the real deploy stage.
    #
    # Unlike Variables#peek, a preview never writes a computed value back to
    # the underlying variables. Any number of previews can be in use at the
    # same time; each one keeps its own cache, so reading the same key twice
    # within a preview evaluates its block only once, while separate previews
    # never share results.
    #
    # When a block itself fetches another variable, that nested fetch is
    # served by this same preview, keeping the whole plan consistent. The
    # dependencies encountered while resolving a key, as well as the source
    # location of any variable, can be inspected.
    class Preview
      # Thread-local handle to the preview currently evaluating a block. This
      # lets a validation wrapper (or any other code that does not execute
      # directly inside the preview's context) route a nested fetch back to
      # the active preview instead of the real configuration.
      def self.within(preview)
        previous = Thread.current[:capistrano_preview]
        Thread.current[:capistrano_preview] = preview
        yield
      ensure
        Thread.current[:capistrano_preview] = previous
      end

      def self.current
        Thread.current[:capistrano_preview]
      end

      # Raised when resolving a variable leads back to a variable that is
      # still being resolved. `path` holds the full dependency cycle,
      # including the repeated key at the end.
      class CircularDependency < RuntimeError
        attr_reader :path

        def initialize(path)
          @path = path
          super("circular dependency detected: #{path.map(&:inspect).join(" -> ")}")
        end
      end

      include Capistrano::ProcHelpers

      def initialize(variables, overrides={})
        @variables = variables
        @overrides = {}
        @cache = {}
        @edges = {}
        @resolving = []
        overrides.each { |key, value| set(key, value) }
      end

      # Registers a simulated input that is local to this preview. It never
      # touches the underlying configuration. Replacing an input discards any
      # value previously cached in this preview, because other blocks may have
      # derived their values from it.
      def set(key, value=nil, &block)
        overrides[key] = block || value
        cache.clear
        edges.clear
        self
      end

      # Resolves `key` using the preview's simulated inputs. This mirrors
      # Variables#fetch, including the default/block fallback, but the resolved
      # value is cached inside the preview instead of replacing the block
      # stored in the underlying configuration.
      def fetch(key, default=nil, &block)
        if resolving.include?(key)
          start = resolving.index(key)
          raise CircularDependency.new(resolving[start..] + [key])
        end
        return cache[key] if cache.key?(key)

        remember_dependency(key)
        resolving.push(key)
        value = begin
          Preview.within(self) do
            resolved = raw_value(key, default, &block)
            while callable_without_parameters?(resolved)
              resolved = variables.evaluate_in_preview(resolved)
            end
            resolved
          end
        ensure
          resolving.pop
        end

        cache[key] = value
      end

      # Returns the keys fetched directly by the block that resolves `key`.
      def dependencies(key)
        edges.fetch(key, []).dup
      end

      # Returns every key reachable from `key` by following nested blocks.
      def transitive_dependencies(key)
        seen = []
        queue = dependencies(key)
        until queue.empty?
          dependency = queue.shift
          next if seen.include?(dependency) || dependency == key
          seen << dependency
          queue.concat(dependencies(dependency))
        end
        seen
      end

      # Forwards to Variables#source_locations so the definition site of a
      # variable can be checked from the preview.
      def source_locations(key)
        variables.source_locations(key)
      end

      def keys
        (variables.keys + overrides.keys).uniq
      end

      def key?(key)
        keys.include?(key)
      end

      # True while this preview is currently resolving `key`.
      def resolving?(key)
        resolving.include?(key)
      end

      # Evaluates a block with the preview as context, so any fetch performed
      # inside the block is resolved by this same preview. This is the default
      # hook used by plain Variables; decorators may override it.
      def evaluate(callable)
        if callable.is_a?(Proc)
          instance_exec(&callable)
        else
          callable.call
        end
      end

      private

      attr_reader :variables, :overrides, :cache, :edges, :resolving

      def remember_dependency(key)
        parent = resolving.last
        return unless parent
        edges[parent] ||= []
        edges[parent] << key unless edges[parent].include?(key)
        edges[key] ||= []
      end

      def raw_value(key, default, &block)
        return overrides[key] if overrides.key?(key)
        if block
          variables.original_value_for(key, &block)
        else
          variables.original_value_for(key, default)
        end
      end
    end
  end
end
