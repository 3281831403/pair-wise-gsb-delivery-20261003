#
# Author:: Progress Software Corporation
# Copyright:: Copyright (c) 2009-2025 Progress Software Corporation and/or its subsidiaries or affiliates. All Rights Reserved.
# License:: Apache License, Version 2.0
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#

require "monitor" unless defined?(Monitor)

module Mixlib
  module Config
    # A path to a configuration value. It behaves like an Array of segments but
    # also renders as the dot-separated path used in diagnostics.
    class ConfigPath < Array
      def initialize(segments = [])
        super(segments)
      end

      def to_s
        join(".")
      end

      alias_method :to_path, :to_s

      def components
        to_a
      end

      def ==(other)
        case other
        when String, Symbol
          to_s == other.to_s
        else
          super
        end
      end

      alias_method :eql?, :==

      def hash
        to_s.hash
      end

      def inspect
        to_s.inspect
      end
    end

    # Mixed into an exception so callers can find out which configuration
    # value failed without wrapping the original exception class.
    module PathTaggedError
      def mixlib_config_path
        @mixlib_config_path || ConfigPath.new
      end

      def original_error
        self
      end

      alias_method :config_path, :mixlib_config_path
      alias_method :failed_path, :mixlib_config_path
      alias_method :path, :mixlib_config_path
    end

    # Kept as a named public error for callers that want a single transaction
    # failure type. The rollback path preserves the original exception class
    # and adds the path metadata to it, so this is mainly useful for rescue
    # clauses that opt in to it.
    class TransactionError < StandardError
      attr_reader :original_error

      def self.===(other)
        other.is_a?(PathTaggedError) || super
      end

      def initialize(message = nil, original_error: nil, path: nil)
        super(message)
        @original_error = original_error
        @mixlib_config_path = ConfigPath.new(path || [])
      end

      include PathTaggedError
    end

    AtomicUpdateError = TransactionError
    ConfigTransactionError = TransactionError

    # Tracks the currently executing transaction and the path of the setter
    # being evaluated. Both stacks are thread-local so independent callers
    # cannot roll each other's work back by accident.
    class ConfigTransaction
      STACK_KEY = :mixlib_config_transaction_stack
      PATH_KEY = :mixlib_config_path_stack

      attr_reader :node, :snapshot

      def self.current
        stack = Thread.current[STACK_KEY]
        stack && stack.last
      end

      def self.active?
        !current.nil?
      end

      def self.run(node, &block)
        snapshot = ConfigSnapshot.new(node)
        stack = (Thread.current[STACK_KEY] ||= [])
        stack << new(node, snapshot)
        begin
          result = yield
          current.commit
          result
        rescue Exception => error
          current.rollback
          raise annotate(error)
        ensure
          stack.pop
        end
      end

      def self.with_path(path)
        return yield unless active?

        stack = (Thread.current[PATH_KEY] ||= [])
        stack << ConfigPath.new(path)
        begin
          yield
        rescue Exception => error
          tag_error(error, stack.last)
          raise
        ensure
          stack.pop
        end
      end

      def self.current_path
        stack = Thread.current[PATH_KEY]
        stack && stack.last
      end

      def self.tag_error(error, path)
        return error if path.nil? || error.nil?
        return error if error.instance_variable_defined?(:@mixlib_config_path)

        error.instance_variable_set(:@mixlib_config_path, ConfigPath.new(path))
        error.extend(PathTaggedError)
        error
      rescue TypeError, FrozenError
        error
      end

      def self.annotate(error)
        return error if error.nil?

        path = if error.respond_to?(:mixlib_config_path) && error.mixlib_config_path
          error.mixlib_config_path
        else
          current_path
        end
        tag_error(error, path)

        # Validation errors already have the canonical message and the exact
        # exception class is part of the public contract. Keep them untouched
        # apart from the path metadata above.
        return error if error.is_a?(Mixlib::Config::UnknownConfigOptionError)

        return error if error.instance_variable_defined?(:@mixlib_config_transaction_message)

        original_message = error.message
        prefix = if path.nil? || path.empty?
          "Atomic configuration update failed"
        else
          "Atomic configuration update failed at #{path}"
        end
        error.define_singleton_method(:message) { "#{prefix}: #{original_message}" }
        error.define_singleton_method(:to_s) { message }
        error.instance_variable_set(:@mixlib_config_transaction_message, true)
        error
      rescue TypeError, FrozenError
        error
      end

      def initialize(node, snapshot)
        @node = node
        @snapshot = snapshot
        @finished = false
      end

      def commit
        @finished = true
      end

      def rollback
        return if @finished

        snapshot.restore
        @finished = true
      end
    end

    # Captures the complete live configuration tree at the start of a
    # transaction. Restoring mutates the original Hash, Array and String
    # objects in place so references obtained before the transaction observe
    # the confirmed state again.
    class ConfigSnapshot
      NodeState = Struct.new(
        :node,
        :configuration,
        :config_contexts,
        :config_context_lists,
        :config_context_hashes,
        :configurables,
        :strict_mode,
        :singleton_methods
      )
      ObjectState = Struct.new(:object, :kind, :contents)

      def initialize(root)
        @node_states = {}
        @object_states = {}
        capture_node(root)
      end

      def restore
        @object_states.values.reverse_each do |state|
          restore_object(state)
        end

        @node_states.each_value do |state|
          restore_node(state)
        end
      end

      private

      def capture_node(node)
        return unless config_node?(node)
        return if @node_states.key?(node.object_id)

        state = NodeState.new(
          node,
          node.configuration,
          node.config_contexts,
          node.config_context_lists,
          node.config_context_hashes,
          node.configurables,
          node.instance_variable_get(:@config_strict_mode),
          node.singleton_methods(false)
        )
        @node_states[node.object_id] = state

        capture_object(node.configuration)
        capture_object(node.config_contexts)
        capture_object(node.config_context_lists)
        capture_object(node.config_context_hashes)
        capture_object(node.configurables)

        capture_value(node.configuration)
        node.configurables.each_value do |configurable|
          next unless configurable.respond_to?(:has_default?) && configurable.has_default?

          capture_value(configurable.default_value)
        end

        node.config_contexts.each_value do |context|
          capture_node(context)
        end

        node.config_context_lists.each_value do |meta|
          capture_object(meta)
          capture_object(meta[:values])
          meta[:values].each do |context|
            capture_node(context)
          end
        end

        node.config_context_hashes.each_value do |meta|
          capture_object(meta)
          capture_object(meta[:values])
          meta[:values].each_value do |context|
            capture_node(context)
          end
        end
      end

      def capture_value(value)
        case value
        when Hash, Array, String
          capture_object(value)
        end
      end

      def capture_object(object)
        return if object.frozen?
        return if @object_states.key?(object.object_id)

        case object
        when Hash
          contents = object.to_a
          @object_states[object.object_id] = ObjectState.new(object, :hash, contents)
          contents.each do |key, value|
            capture_value(key)
            capture_value(value)
          end
        when Array
          contents = object.dup
          @object_states[object.object_id] = ObjectState.new(object, :array, contents)
          contents.each { |value| capture_value(value) }
        when String
          contents = object.dup
          @object_states[object.object_id] = ObjectState.new(object, :string, contents)
        end
      end

      def restore_object(state)
        object = state.object
        case state.kind
        when :hash
          object.clear
          state.contents.each { |key, value| object[key] = value }
        when :array
          object.replace(state.contents)
        when :string
          object.replace(state.contents)
        end
      end

      def restore_node(state)
        node = state.node
        restore_public_methods(node, state.singleton_methods)
        node.configuration = state.configuration
        node.config_contexts = state.config_contexts
        node.config_context_lists = state.config_context_lists
        node.config_context_hashes = state.config_context_hashes
        node.configurables = state.configurables
        node.instance_variable_set(:@config_strict_mode, state.strict_mode)
      end

      def restore_public_methods(node, original_methods)
        added_methods = node.singleton_methods(false) - original_methods
        singleton_class = node.singleton_class
        added_methods.each do |method_name|
          begin
            singleton_class.send(:remove_method, method_name)
          rescue NameError
            # A hook may have already removed or redefined the method.
          end
        end
      end

      def config_node?(node)
        node.is_a?(Module) && node.singleton_class.ancestors.include?(Mixlib::Config)
      rescue TypeError
        false
      end
    end
  end
end
