# frozen_string_literal: true

require "dry/system/constants"

module Dry
  module System
    # Default auto-registration implementation
    #
    # This is currently configured by default for every System::Container.
    # Auto-registrar objects are responsible for loading files from configured
    # auto-register paths and registering components automatically within the
    # container.
    #
    # @api private
    class AutoRegistrar
      # Compares two component source file paths to determine whether they refer to the
      # same file on the local filesystem.
      #
      # On case-insensitive filesystems (the default on Windows, detected through
      # `File::FNM_SYSCASE`), paths that differ only in case describe the same file and
      # compare as equal. On case-sensitive filesystems, an exact string comparison is
      # used instead.
      #
      # The comparison is isolated in this small object so that it can be replaced (for
      # example via {AutoRegistrar#initialize}) and the case-insensitive behavior can be
      # exercised deterministically regardless of the host platform.
      #
      # @api private
      class PathEquality
        # @return [Boolean] whether path comparisons ignore case
        attr_reader :case_insensitive

        # @api private
        def self.default
          new(case_insensitive: case_insensitive_filesystem?)
        end

        # Returns true when the local filesystem treats paths as case-insensitive, such
        # as the default Windows filesystem. Isolated into its own method so the platform
        # behavior can be swapped in tests.
        #
        # @return [Boolean]
        #
        # @api private
        def self.case_insensitive_filesystem?
          File::FNM_SYSCASE.nonzero?
        end

        # @api private
        def initialize(case_insensitive: false)
          @case_insensitive = case_insensitive
        end

        # Returns true when the two paths refer to the same file
        #
        # @param path [String, Pathname]
        # @param other_path [String, Pathname]
        # @return [Boolean]
        #
        # @api private
        def call(path, other_path)
          path = path.to_s
          other_path = other_path.to_s

          if case_insensitive
            path.casecmp?(other_path)
          else
            path == other_path
          end
        end

        # @api private
        def ==(other)
          other.is_a?(self.class) && other.case_insensitive == case_insensitive
        end
        alias_method :eql?, :==

        # @api private
        def hash
          [self.class, case_insensitive].hash
        end
      end

      attr_reader :container, :path_equality

      def initialize(container, path_equality: PathEquality.default)
        @container = container
        @path_equality = path_equality
      end

      # @api private
      def finalize!
        container.component_dirs.each do |component_dir|
          call(component_dir) if component_dir.auto_register?
        end
      end

      # @api private
      def call(component_dir)
        components_by_key = {}
        conflicts = []

        component_dir.each_component do |component|
          next unless component.auto_register?

          if (existing = components_by_key[component.key])
            classify(component, existing, components_by_key, conflicts)
          else
            components_by_key[component.key] = component
          end
        end

        raise DuplicateComponentError.new(conflicts) if conflicts.any?

        components_by_key.each_value do |component|
          next if container.registered?(component.key)

          container.register(component.key, memoize: component.memoize?) { component.instance }
        end
      end

      private

      # Distinguishes the three kinds of inputs that can share a component key:
      #
      # 1. Two paths that only differ in case on a case-insensitive filesystem. These
      #    resolve to the same source file, so the first component is kept as-is.
      # 2. Components provided by different namespaces. Each namespace may legitimately
      #    contribute the same key; the earlier namespace wins (and is kept), matching
      #    the container's established namespace precedence when resolving components.
      # 3. Two distinct source files within the *same* namespace producing the same key.
      #    This is a genuine conflict and is recorded, with both paths, so it can be
      #    reported before any component is loaded.
      def classify(component, existing, components_by_key, conflicts)
        if same_source?(component.file_path, existing.file_path)
          # Same underlying file reached via differently-cased paths: keep the first
          # registration rather than treating the duplicate scan result as a conflict.
          components_by_key[component.key] = existing
        elsif component.namespace == existing.namespace
          # Distinct files inside the same namespace claiming one key is a real conflict.
          conflicts << [component.key, existing.file_path, component.file_path]
        else
          # Different namespaces may each provide the key; earlier namespace wins.
          components_by_key[component.key] = existing
        end
      end

      def same_source?(path, other_path)
        path_equality.call(path, other_path)
      end
    end
  end
end
