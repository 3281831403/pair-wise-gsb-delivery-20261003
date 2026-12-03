require "capistrano/proc_helpers"

module Capistrano
  class Configuration
    # Holds the variables assigned at Capistrano runtime via `set` and retrieved
    # with `fetch`. Does internal bookkeeping to help identify user mistakes
    # like spelling errors or unused variables that may lead to unexpected
    # behavior.
    class Variables
      CAPISTRANO_LOCATION = File.expand_path("../..", __FILE__).freeze
      IGNORED_LOCATIONS = [
        "#{CAPISTRANO_LOCATION}/configuration/variables.rb:",
        "#{CAPISTRANO_LOCATION}/configuration.rb:",
        "#{CAPISTRANO_LOCATION}/dsl/env.rb:",
        "/dsl.rb:",
        "/forwardable.rb:"
      ].freeze
      private_constant :CAPISTRANO_LOCATION, :IGNORED_LOCATIONS

      include Capistrano::ProcHelpers

      def initialize(values={})
        @trusted_keys = []
        @fetched_keys = []
        @locations = {}
        @callables = {}
        @values = values
        @trusted = true
      end

      def untrusted!
        @trusted = false
        yield
      ensure
        @trusted = true
      end

      def set(key, value=nil, &block)
        @trusted_keys << key if trusted? && !@trusted_keys.include?(key)
        remember_location(key)
        assign(key, block || value)
        trace_set(key)
        values[key]
      end

      def fetch(key, default=nil, &block)
        fetched_keys << key unless fetched_keys.include?(key)
        peek(key, default, &block)
      end

      # Internal use only.
      def peek(key, default=nil, &block)
        value = fetch_for(key, default, &block)
        while callable_without_parameters?(value)
          value = (values[key] = value.call)
        end
        value
      end

      def fetch_for(key, default, &block)
        block ? values.fetch(key, &block) : values.fetch(key, default)
      end

      # Internal use only. Returns the value as it was originally assigned to
      # `key` before any lazy evaluation. A block (or other zero-arity
      # callable) is returned untouched, allowing a Preview to evaluate its own
      # copy without forcing or replacing this configuration's memoized value.
      # Keys that were assigned plain values behave exactly like `fetch_for`.
      def original_value_for(key, default=nil, &block)
        return callables[key] if callables.key?(key)
        fetch_for(key, default, &block)
      end

      # Internal use only. Hook used by Preview to evaluate a deferred block.
      # Running the block in the preview's context keeps every nested fetch
      # inside the same preview.
      def evaluate_in_preview(callable)
        Configuration::Preview.current.evaluate(callable)
      end

      # Builds an isolated Preview that can read the same configuration using
      # simulated inputs. The preview caches its own results and never mutates
      # this object, so the real deploy stage still evaluates its blocks
      # independently and the read-only default / used-key bookkeeping here is
      # unaffected. Multiple previews can coexist.
      def preview(overrides={})
        Preview.new(self, overrides)
      end

      def delete(key)
        callables.delete(key)
        values.delete(key)
      end

      def trusted_keys
        @trusted_keys.dup
      end

      def untrusted_keys
        keys - @trusted_keys
      end

      def keys
        values.keys
      end

      # Keys that have been set, but which have never been fetched.
      def unused_keys
        keys - fetched_keys
      end

      # Returns an array of source file location(s) where the given key was
      # assigned (i.e. where `set` was called). If the key was never assigned,
      # returns `nil`.
      def source_locations(key)
        locations[key]
      end

      private

      attr_reader :locations, :values, :fetched_keys, :callables

      def assign(key, value)
        if callable_without_parameters?(value)
          callables[key] = value
        else
          callables.delete(key)
        end
        values[key] = value
      end

      def trusted?
        @trusted
      end

      def remember_location(key)
        location = caller.find do |line|
          IGNORED_LOCATIONS.none? { |i| line.include?(i) }
        end
        (locations[key] ||= []) << location
      end

      def trace_set(key)
        return unless fetch(:print_config_variables, false)
        puts "Config variable set: #{key.inspect} => #{values[key].inspect}"
      end
    end
  end
end
