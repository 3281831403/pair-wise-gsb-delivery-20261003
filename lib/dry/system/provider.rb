# frozen_string_literal: true

require "dry/system/constants"

module Dry
  module System
    # Providers can prepare and register one or more objects and typically work with third
    # party code. A typical provider might be for a database library, or an API client.
    #
    # The particular behavior for any provider is defined in a {Provider::Source}, which
    # is a subclass created when you run {Container.register_provider} or
    # {Dry::System.register_provider_source}. The Source provides this behavior through
    # methods for each of the steps in the provider lifecycle: `prepare`, `start`, and
    # `run`. These methods typically create and configure various objects, then register
    # them with the {#provider_container}.
    #
    # The Provider manages this lifecycle by implementing common behavior around the
    # lifecycle steps, such as running step callbacks, and only running steps when
    # appropriate for the current status of the lifecycle.
    #
    # Providers can be registered via {Container.register_provider}.
    #
    # @example Simple provider
    #   class App < Dry::System::Container
    #     register_provider(:logger) do
    #       prepare do
    #         require "logger"
    #       end
    #
    #       start do
    #         register(:logger, Logger.new($stdout))
    #       end
    #     end
    #   end
    #
    #   App[:logger] # returns configured logger
    #
    # @example Using an external Provider Source
    #   class App < Dry::System::Container
    #     register_provider(:logger, from: :some_external_provider_source) do
    #       configure do |config|
    #         config.log_level = :debug
    #       end
    #
    #       after :start do
    #         register(:my_extra_logger, resolve(:logger))
    #       end
    #     end
    #   end
    #
    #   App[:my_extra_logger] # returns the extra logger registered in the callback
    #
    # @api public
    class Provider
      # Returns the provider's unique name.
      #
      # @return [Symbol]
      #
      # @api public
      attr_reader :name

      # Returns the default namespace for the provider's container keys.
      #
      # @return [Symbol,String]
      #
      # @api public
      attr_reader :namespace

      # Returns an array of lifecycle steps that have been run.
      #
      # @return [Array<Symbol>]
      #
      # @example
      #   provider.statuses # => [:prepare, :start]
      #
      # @api public
      attr_reader :statuses

      # Returns the name of the currently running step, if any.
      #
      # @return [Symbol, nil]
      #
      # @api private
      attr_reader :step_running
      private :step_running

      # Returns the container for the provider.
      #
      # This is where the provider's source will register its components, which are then
      # later marged into the target container after the `prepare` and `start` lifecycle
      # steps.
      #
      # @return [Dry::Core::Container]
      #
      # @api public
      attr_reader :provider_container
      alias_method :container, :provider_container

      # Returns the target container for the provider.
      #
      # This is the container with which the provider is registered (via
      # {Dry::System::Container.register_provider}).
      #
      # Registered components from the provider's container will be merged into this
      # container after the `prepare` and `start` lifecycle steps.
      #
      # @return [Dry::System::Container]
      #
      # @api public
      attr_reader :target_container
      alias_method :target, :target_container

      # Returns the provider's source
      #
      # The source provides the specific behavior for the provider via methods
      # implementing the lifecycle steps.
      #
      # The provider's source is defined when registering a provider with the container,
      # or an external provider source.
      #
      # @see Dry::System::Container.register_provider
      # @see Dry::System.register_provider_source
      #
      # @return [Dry::System::Provider::Source]
      #
      # @api private
      attr_reader :source

      # Returns the keys this provider has registered in its target container.
      #
      # These are the components withdrawn from the target container when the provider
      # is reset, so that a subsequent start can register replacement components under
      # the same keys.
      #
      # @return [Array<String>]
      #
      # @see #reset
      #
      # @api public
      attr_reader :applied_keys

      # @api private
      attr_reader :observer
      private :observer

      # @api private
      # rubocop:disable Style/KeywordParametersOrder
      def initialize(name:, namespace: nil, target_container:, source_class:, source_options: {},
                     observer: nil, &)
        @name = name
        @namespace = namespace
        @target_container = target_container
        @observer = observer

        @provider_container = build_provider_container
        @statuses = []
        @step_running = nil
        @applied = {}
        @applied_keys = []
        @dependencies = []
        @pending_dependencies = []

        @source = source_class.new(
          **source_options,
          provider_container: provider_container,
          target_container: target_container,
          &
        )
      end
      # rubocop:enable Style/KeywordParametersOrder

      # Runs the `prepare` lifecycle step.
      #
      # Also runs any callbacks for the step, and then merges any registered components
      # from the provider container into the target container.
      #
      # @return [self]
      #
      # @api public
      def prepare
        run_step(:prepare)
      end

      # Runs the `start` lifecycle step.
      #
      # Also runs any callbacks for the step, and then merges any registered components
      # from the provider container into the target container.
      #
      # If this start happens while another provider's step is running (e.g. a provider
      # starting a dependency via `target.start`), the running provider is recorded as
      # depending on this one.
      #
      # @return [self]
      #
      # @api public
      def start
        run_step(:prepare)
        run_step(:start)

        observer&.note_provider_start(self)

        self
      end

      # Runs the `stop` lifecycle step.
      #
      # Also runs any callbacks for the step.
      #
      # Components this provider registered in the target container are left in place by
      # this step: they remain available for any work already holding a reference to
      # them. {#reset} withdraws them when a replacement start is about to take over.
      #
      # @return [self]
      #
      # @api public
      def stop
        return self unless started?

        run_step(:stop)
      end

      # Returns true if the provider's `prepare` lifecycle step has run
      #
      # @api public
      def prepared?
        statuses.include?(:prepare)
      end

      # Returns true if the provider's `start` lifecycle step has run
      #
      # @api public
      def started?
        statuses.include?(:start)
      end

      # Returns true if the provider's `stop` lifecycle step has run
      #
      # @api public
      def stopped?
        statuses.include?(:stop)
      end

      # Returns true if the provider is started and has not been stopped since.
      #
      # {#started?} records that a start happened at some point; `running?` additionally
      # requires that no stop has happened after it. Restart decisions use this so a
      # provider that has just been stopped counts as stopped.
      #
      # @return [Boolean]
      #
      # @api public
      def running?
        started? && !stopped?
      end

      # Returns the names of providers this provider depended on during its last
      # successful start.
      #
      # A provider depends on another when, while its lifecycle steps run, it resolves a
      # component registered by that other provider (or starts it directly). These
      # dependencies are discovered from what the provider actually used, so no separate
      # dependency declaration is needed.
      #
      # @return [Array<Symbol>]
      #
      # @api public
      def observed_dependencies
        @dependencies.dup
      end

      # Records a dependency on another provider.
      #
      # The dependency only becomes observable once the provider starts successfully, so
      # a failed restart leaves the previously observed dependencies in place.
      #
      # @api private
      def add_dependency(name)
        name = name.to_sym
        @pending_dependencies << name unless @pending_dependencies.include?(name)
      end

      # Makes the dependencies observed during the current start authoritative.
      #
      # @api private
      def commit_dependencies
        @dependencies = @pending_dependencies
        @pending_dependencies = []
      end

      # Returns the target container keys owned by this provider.
      #
      # @return [Hash{String => Object}]
      #
      # @api private
      def applied
        @applied
      end

      # Withdraws this provider's components, clears the lifecycle statuses, and prepares
      # the provider to run its steps again.
      #
      # This is the point where a replacement start takes over from the components left in
      # place by {#stop}. Existing components stay available until this runs.
      #
      # Only components this provider still owns are withdrawn: a key whose item was
      # replaced by someone else in the meantime is left alone.
      #
      # @return [self]
      #
      # @api public
      def reset
        applied_keys.each do |key|
          if target_container.registered?(key) &&
             target_container._container[key].equal?(applied[key])
            target_container._container.delete(key)
          end
        end

        # The provider container belongs to this provider alone. Clearing it means the
        # next start can register each component afresh instead of raising a duplicate
        # registration error, including when a previous start failed part-way through.
        provider_container.keys.each do |key|
          provider_container._container.delete(key)
        end

        @applied = {}
        @applied_keys = []
        @statuses = []
        @pending_dependencies = []

        self
      end

      private

      # @api private
      def build_provider_container
        container = Core::Container.new

        case namespace
        when String, Symbol
          container.namespace(namespace) { |c| return c }
        when true
          container.namespace(name) { |c| return c }
        when nil
          container
        else
          raise ArgumentError,
            "+namespace:+ must be true, string or symbol: #{namespace.inspect} given."
        end
      end

      # @api private
      def run_step(step_name)
        return self if step_running? || statuses.include?(step_name)

        @step_running = step_name

        observer&.step_started(self, step_name)

        begin
          source.run_callback(:before, step_name)
          source.public_send(step_name)
          source.run_callback(:after, step_name)
        rescue Exception # rubocop:disable Lint/RescueException
          # Leave lifecycle bookkeeping consistent so a later restart can retry this
          # step instead of believing it already ran.
          statuses.delete(step_name)
          @step_running = nil
          observer&.step_finished(self, step_name)
          raise
        end

        statuses << step_name

        begin
          apply
        rescue Exception # rubocop:disable Lint/RescueException
          statuses.delete(step_name)
          raise
        ensure
          @step_running = nil
          observer&.step_finished(self, step_name)
        end

        if step_name == :start
          commit_dependencies
        end

        observer&.step_completed(self, step_name)

        self
      end

      # Returns true if a step is currenly running.
      #
      # This is important for short-circuiting the invocation of {#run_step} and avoiding
      # infinite loops if a provider step happens to result in resolution of a component
      # with the same root key as the provider's own name (which ordinarily results in
      # that provider being started).
      #
      # @return [Boolean]
      #
      # @see {#run_step}
      #
      # @api private
      def step_running?
        !!step_running
      end

      # Registers any components from the provider's container in the main container.
      #
      # Called after each lifecycle step runs.
      #
      # @return [self]
      #
      # @api private
      def apply
        provider_container.each_key do |key|
          next if target_container.registered?(key)

          # Access the provider's container items directly so that we can preserve all
          # their options when we merge them with the target container (e.g. if a
          # component in the provider container was registered with a block, we want block
          # registration behavior to be exhibited when later resolving that component from
          # the target container). TODO: Make this part of dry-system's public API.
          item = provider_container._container[key]

          if item.callable?
            target_container.register(key, **item.options, &item.item)
          else
            target_container.register(key, item.item, **item.options)
          end

          # Remember the exact item object we put in the target container, so that
          # {#reset} only withdraws components this provider still owns.
          applied[key] = target_container._container[key]
          applied_keys << key unless applied_keys.include?(key)
        end

        self
      end
    end
  end
end
