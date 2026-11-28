# frozen_string_literal: true

module Dry
  module System
    # Error raised when import is called on an already finalized container
    #
    # @api public
    ContainerAlreadyFinalizedError = Class.new(StandardError)

    # Error raised when a component dir is added to configuration more than once
    #
    # @api public
    ComponentDirAlreadyAddedError = Class.new(StandardError) do
      def initialize(dir)
        super("Component directory #{dir.inspect} already added")
      end
    end

    # Error raised when a configured component directory could not be found
    #
    # @api public
    ComponentDirNotFoundError = Class.new(StandardError) do
      def initialize(dir)
        super("Component dir '#{dir}' not found")
      end
    end

    # Error raised when a namespace for a component dir is added to configuration more
    # than once
    #
    # @api public
    NamespaceAlreadyAddedError = Class.new(StandardError) do
      def initialize(path)
        path_label = path ? "path #{path.inspect}" : "root path"

        super("Namespace for #{path_label} already added")
      end
    end

    # Error raised when attempting to register provider using a name that has already been
    # registered
    #
    # @api public
    ProviderAlreadyRegisteredError = Class.new(ArgumentError) do
      def initialize(provider_name)
        super("Provider #{provider_name.inspect} has already been registered")
      end
    end

    # Error raised when a named provider could not be found
    #
    # @api public
    ProviderNotFoundError = Class.new(ArgumentError) do
      def initialize(name)
        super("Provider #{name.inspect} not found")
      end
    end

    # Error raised when a named provider source could not be found
    #
    # @api public
    ProviderSourceNotFoundError = Class.new(StandardError) do
      def initialize(name:, group:, keys:)
        msg = "Provider source not found: #{name.inspect}, group: #{group.inspect}"

        key_list = keys.map { |key| "- #{key[:name].inspect}, group: #{key[:group].inspect}" }
        msg += "Available provider sources:\n\n#{key_list}"

        super(msg)
      end
    end

    # Error raised when trying to use a plugin that does not exist.
    #
    # @api public
    PluginNotFoundError = Class.new(StandardError) do
      def initialize(plugin_name)
        super("Plugin #{plugin_name.inspect} does not exist")
      end
    end

    # Exception raise when a plugin dependency failed to load
    #
    # @api public
    PluginDependencyMissing = Class.new(StandardError) do
      # @api private
      def initialize(plugin, message, gem = nil)
        details = gem ? "#{message} - add #{gem} to your Gemfile" : message
        super("dry-system plugin #{plugin.inspect} failed to load its dependencies: #{details}")
      end
    end

    # Exception raised when auto-registerable component is not loadable
    #
    # This covers three related situations, all of which are reported against the
    # component being loaded:
    #
    # - The component's constant could not be found after loading its source file.
    # - The component's source file raised while it was being loaded (`load_error`
    #   then holds the original exception, which is also available as the `cause`).
    # - A constant with the expected name exists, but it is provided by a different
    #   source file than the component's own (`defined_in` then holds that file), so
    #   it must not be treated as a successful load of this component.
    #
    # @api public
    ComponentNotLoadableError = Class.new(NameError) do
      # @return [Dry::System::Component] the component that could not be loaded
      attr_reader :component

      # @return [Exception, nil] the error raised while loading the component's file
      attr_reader :load_error

      # @return [String, nil] the source file the component was expected to load
      attr_reader :source_path

      # @return [String, nil] the source file that actually provides the constant
      attr_reader :defined_in

      # @api private
      def initialize(component, error = nil,
                     corrections: nil,
                     source_path: nil,
                     load_error: nil,
                     defined_in: nil,
                     constant_name: nil)
        @component = component
        @load_error = load_error
        @source_path = source_path
        @defined_in = defined_in

        corrections = self.class.corrections_for(error) if corrections.nil? && error
        full_class_name = self.class.full_class_name_for(error, constant_name, component)

        message = [
          "Component '#{component.key}' is not loadable.",
          "Looking for #{full_class_name}."
        ]

        if corrections&.any?
          case_correction = corrections.find { |correction| correction.casecmp?(full_class_name) }
          if case_correction
            acronyms_needed = case_correction.split("::").difference(full_class_name.split("::"))
            stringified_acronyms_needed = acronyms_needed.map { |acronym|
              "'#{acronym}'"
            } .join(", ")
            message <<
              <<~ERROR_MESSAGE

                You likely need to add:

                    acronym(#{stringified_acronyms_needed})

                to your container's inflector, since we found a #{case_correction} class.
              ERROR_MESSAGE
          else
            message << DidYouMean.formatter.message_for(corrections)
          end
        end

        details = []
        details << "Loaded from #{source_path}." if source_path
        if load_error
          details << "It raised #{load_error.class}: #{first_line(load_error.message)}"
        end
        if defined_in
          details << "The #{full_class_name} constant found at runtime comes from " \
                     "#{defined_in}, not from this component, so it is not treated " \
                     "as a successful load."
        end
        message << details.join("\n") unless details.empty?

        super(message.join("\n"))
      end

      # @api private
      def self.full_class_name_for(error, constant_name, component)
        if error
          begin
            if error.respond_to?(:receiver) && error.respond_to?(:name)
              receiver = error.receiver
              return error.name.to_s if receiver.nil? || receiver == Object

              return [receiver, error.name].join("::")
            end
          rescue ArgumentError
            # Errors without an available receiver fall through to the constant
            # name the component expects.
          end
        end

        constant_name || component.key
      end

      # @api private
      def self.corrections_for(error)
        return [] unless error.respond_to?(:receiver) && error.respond_to?(:name)

        DidYouMean::ClassNameChecker.new(error).corrections
      rescue ArgumentError
        []
      end

      private

      def first_line(text)
        text.to_s.lines.first.to_s.strip
      end
    end
  end
end
