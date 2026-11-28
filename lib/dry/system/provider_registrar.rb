# frozen_string_literal: true

require "pathname"

require "dry/system/errors"
require "dry/system/constants"
require "dry/system/provider_restart"

module Dry
  module System
    # Default provider registrar implementation
    #
    # This is currently configured by default for every Dry::System::Container. The
    # provider registrar is responsible for loading provider files and exposing an API for
    # running the provider lifecycle steps.
    #
    # @api public
    # @since 1.1.0
    class ProviderRegistrar
      # @api private
      attr_reader :providers

      # @api private
      attr_reader :container

      # Returns the container exposed to providers as `target_container`.
      #
      # @return [Dry::System::Container]
      #
      # @api public
      # @since 1.1.0
      alias_method :target_container, :container

      # @api private
      def initialize(container)
        @providers = {}
        @container = container
        @loaded = Set.new
        @step_stack = []
        @finalized = false
      end

      # Marks the registrar as finalized.
      #
      # The registrar stays mutable so providers can be restarted after finalization; new
      # providers are refused through {#register_provider} instead.
      #
      # @api private
      def finalize_registrar
        @finalized = true
        self
      end

      # rubocop:disable Metrics/PerceivedComplexity

      # @see Container.register_provider
      # @api private
      def register_provider(name, from: nil, source: nil, if: true, **provider_options, &)
        if finalized? && !restarting?
          raise FrozenError,
            "can't modify finalized provider registrar (when attempting to register #{name.inspect})"
        end

        raise ProviderAlreadyRegisteredError, name if providers.key?(name)
        if from && source.is_a?(Class)
          raise ArgumentError, "You must supply a block when using a provider source"
        end

        if block_given? && source.is_a?(Class)
          raise ArgumentError, "You must supply only a `source:` option or a block, not both"
        end

        return self unless binding.local_variable_get(:if)

        provider =
          if from
            build_provider_from_source(
              name,
              source: source || name,
              group: from,
              options: provider_options,
              &
            )
          else
            build_provider(
              name,
              source: source,
              options: provider_options,
              &
            )
          end

        providers[provider.name] = provider

        self
      end

      # rubocop:enable Metrics/PerceivedComplexity

      # Returns a provider if it can be found or loaded, otherwise nil
      #
      # @return [Dry::System::Provider, nil]
      #
      # @api public
      def [](provider_name)
        provider_name = provider_name.to_sym

        if (provider = providers[provider_name])
          return provider
        end

        return if finalized?

        require_provider_file(provider_name)

        providers[provider_name]
      end

      # @api public
      alias_method :find_and_load_provider, :[]

      # @api private
      def key?(provider_name)
        providers.key?(provider_name)
      end

      # Returns all provider files within the configured provider_paths.
      #
      # Searches for files in the order of the configured provider_paths. In the case of multiple
      # identically-named boot files within different provider_paths, the file found first will be
      # returned, and other matching files will be discarded.
      #
      # This method is public to allow other tools extending dry-system (like dry-rails)
      # to access a canonical list of real, in-use provider files.
      #
      # @see Container.provider_paths
      #
      # @return [Array<Pathname>]
      # @api public
      def provider_files
        @provider_files ||= provider_paths.each_with_object([[], []]) { |path, (provider_files, loaded)|
          files = ::Dir["#{path}/#{RB_GLOB}"]

          files.each do |file|
            basename = ::File.basename(file)

            unless loaded.include?(basename)
              provider_files << Pathname(file)
              loaded << basename
            end
          end
        }.first
      end

      # Extension point for subclasses to customize their
      # provider source superclass. Expected to be a subclass
      # of Dry::System::Provider::Source
      #
      # @api public
      # @since 1.1.0
      def provider_source_class = Dry::System::Provider::Source

      # Extension point for subclasses to customize initialization
      # params for provider_source_class
      #
      # @api public
      # @since 1.1.0
      def provider_source_options = {}

      # @api private
      def finalize!
        provider_files.each do |path|
          load_provider(path)
        end

        providers.each_value(&:start)

        finalize_registrar
      end

      # Returns true if the registrar has been finalized.
      #
      # @return [Boolean]
      #
      # @api private
      def finalized?
        @finalized.equal?(true)
      end

      # @api private
      def shutdown
        providers.each_value(&:stop)
        self
      end

      # @api private
      def prepare(provider_name)
        with_provider(provider_name, &:prepare)
        self
      end

      # @api private
      def start(provider_name)
        with_provider(provider_name, &:start)
        self
      end

      # @api private
      def stop(provider_name)
        with_provider(provider_name, &:stop)
        self
      end

      # Restarts the given providers, together with any started providers that depend on
      # them, while leaving every other provider running.
      #
      # The restart is staged so that each provider is only stopped after every provider
      # depending on it has been stopped, and only started after every provider it depends
      # on has been started.
      #
      # Stopping leaves the stopped provider's components in the container, so work that
      # already holds a reference to them can finish. The components are withdrawn just
      # before the provider is started again, which is where replacements take over.
      #
      # If a provider fails to start, the providers that depend on it are not started;
      # they are reported as blocked, while providers unrelated to the failure keep
      # running and remain available.
      #
      # @example
      #   result = MyApp.providers.restart(:db)
      #   result.success?              # => false
      #   result.failure_phase         # => :start
      #   result.failed_provider       # => :reporting
      #   result.available             # => [:logger, :audit]
      #   result.stop_order            # => [:reporting, :db]
      #   result.start_order           # => [:db, :reporting]
      #
      # @param provider_names [Array<Symbol>] the providers to restart
      # @param on_event [#call, nil] called with each {ProviderRestart::Event} as it
      #   happens, so a log can follow the maintenance while it runs
      #
      # @return [Dry::System::ProviderRestart::Result]
      #
      # @raise [Dry::System::ProviderNotFoundError] if a provider cannot be found
      # @raise [Dry::System::ProviderRestartOrderError] if the providers' dependencies
      #   form a cycle
      #
      # @api public
      def restart(*provider_names, on_event: nil, &block)
        requested = provider_names.flatten.map { |name| with_provider(name) { |provider| provider.name } }.uniq

        plan = build_restart_plan(requested)

        execute_restart(plan, on_event: on_event || block)
      end

      # Returns the dependency-restricted providers that must restart alongside the given
      # providers, without running any lifecycle steps.
      #
      # @param provider_names [Array<Symbol>]
      #
      # @return [Dry::System::ProviderRestart::Plan]
      #
      # @see #restart
      #
      # @api public
      def restart_plan(*provider_names)
        requested = provider_names.flatten.map { |name| with_provider(name) { |provider| provider.name } }.uniq

        build_restart_plan(requested)
      end

      # Returns the provider whose lifecycle step is currently running, if any.
      #
      # While a step runs, resolutions the provider makes from the target container are
      # attributed to it, which is how provider dependencies are discovered.
      #
      # @return [Dry::System::Provider, nil]
      #
      # @api private
      def active_provider
        step_stack.last
      end

      # Records that the provider currently running a step resolved a component.
      #
      # @api private
      def note_resolution(key)
        note_dependency_on(provider_owning_key(key))
      end

      # Records that the provider currently running a step started another provider.
      #
      # @api private
      def note_provider_start(provider)
        note_dependency_on(provider)
      end

      # Called by a provider when one of its lifecycle steps begins.
      #
      # Nested provider starts push their own entry, so attribution follows the innermost
      # step.
      #
      # @api private
      def step_started(provider, _step)
        step_stack << provider
      end

      # Called by a provider when one of its lifecycle steps finishes.
      #
      # @api private
      def step_finished(provider, _step)
        index = step_stack.rindex { |running| running.equal?(provider) }

        step_stack.delete_at(index) if index
      end

      # Called by a provider after a lifecycle step completes successfully.
      #
      # @api private
      def step_completed(_provider, _step); end

      # Returns true while a restart is in progress.
      #
      # The container allows registrations during this window so a restarted provider can
      # replace its components even after the container was frozen.
      #
      # @return [Boolean]
      #
      # @api private
      def restarting?
        @restarting.equal?(true)
      end

      private

      # @api private
      def provider_paths
        provider_dirs = container.config.provider_dirs

        provider_dirs.map { |dir|
          dir = Pathname(dir)

          if dir.relative?
            container.root.join(dir)
          else
            dir
          end
        }
      end

      def build_provider(name, options:, source: nil, &)
        source_class = source || Provider::Source.for(
          name: name,
          superclass: provider_source_class,
          &
        )

        source_options =
          if source_class < provider_source_class
            provider_source_options
          else
            {}
          end

        Provider.new(
          **options,
          name: name,
          target_container: target_container,
          source_class: source_class,
          source_options: source_options,
          observer: self
        )
      end

      def build_provider_from_source(name, source:, group:, options:, &)
        provider_source = System.provider_sources.resolve(name: source, group: group)

        source_options =
          if provider_source.source <= provider_source_class
            provider_source_options
          else
            {}
          end

        Provider.new(
          **provider_source.provider_options,
          **options,
          name: name,
          target_container: target_container,
          source_class: provider_source.source,
          source_options: source_options,
          observer: self,
          &
        )
      end

      # Prepares the providers taking part in a restart, plus any started providers that
      # depend on them, and computes the stop and start orders.
      #
      # @return [Dry::System::ProviderRestart::Plan]
      #
      # @api private
      def build_restart_plan(requested)
        participants = restart_participants(requested)

        ProviderRestart::Plan.new(
          requested: requested,
          stop_order: topological_order(participants, direction: :dependents),
          start_order: topological_order(participants, direction: :dependencies),
          untouched: providers.keys - participants
        )
      end

      # Returns the requested providers plus every started provider that transitively
      # depends on any of them.
      #
      # Providers that were never started are not pulled in: they have no components in
      # use, so a restart of their dependency does not need to touch them.
      #
      # @api private
      def restart_participants(requested)
        participants = requested.dup

        loop do
          added = providers.each_value.filter_map { |provider|
            next if participants.include?(provider.name)
            next unless provider.running? || restart_pending?(provider.name)
            next if (provider.observed_dependencies & participants).empty?

            provider.name
          }

          break if added.empty?

          participants.concat(added)
        end

        # Keep the registrar's registration order within each dependency tier, so a
        # restart involving independent providers is still predictable.
        providers.keys.select { |name| participants.include?(name) }
      end

      # Returns true if the provider was stopped by an earlier restart but never brought
      # back up because one of its dependencies failed.
      #
      # Such a provider is still part of the maintenance: the next restart that touches
      # its dependencies should try to start it again.
      #
      # @api private
      def restart_pending?(name)
        pending_restart.include?(name.to_sym)
      end

      # @api private
      def pending_restart
        @pending_restart ||= []
      end

      # Orders providers so that each one appears after everything it points at.
      #
      # With `direction: :dependencies`, a provider appears after the providers it
      # depends on (a suitable start order). With `direction: :dependents`, a provider
      # appears after the providers that depend on it (a suitable stop order).
      #
      # @api private
      def topological_order(participants, direction:)
        edges = participants.to_h { |name|
          deps = provider_dependencies(name).select { |dep| participants.include?(dep) }

          if direction == :dependents
            [name, participants.select { |other| provider_dependencies(other).include?(name) }]
          else
            [name, deps]
          end
        }

        ordered = []
        remaining = participants.dup

        until remaining.empty?
          ready = remaining.select { |name| edges.fetch(name).all? { |dep| ordered.include?(dep) } }

          raise ProviderRestartOrderError, remaining if ready.empty?

          ordered.concat(ready)
          remaining -= ready
        end

        ordered
      end

      # @api private
      def provider_dependencies(name)
        provider = providers[name]

        provider ? provider.observed_dependencies : []
      end

      # @api private
      def execute_restart(plan, on_event: nil)
        events = []
        failures = []
        stopped = []
        started = []
        blocked = []

        record = ->(event) {
          events << event
          on_event&.call(event)
        }

        previous_restarting = @restarting
        @restarting = true

        begin
          stop_restart_participants(plan, record: record, failures: failures, stopped: stopped)

          # A provider that failed to stop keeps its existing resources. Starting it again
          # would create a second set of connections, so it is skipped along with the
          # providers that depend on it.
          failed_to_stop = failures.select { |failure| failure.phase == :stop }.map(&:provider)

          start_restart_participants(
            plan,
            record: record,
            failures: failures,
            started: started,
            blocked: blocked,
            failed_to_stop: failed_to_stop
          )
        ensure
          @restarting = previous_restarting

          # Remember which providers could not be started so a later restart that
          # succeeds can bring them up.
          pending_restart.concat(blocked)
          pending_restart.uniq!
          pending_restart.reject! { |name| providers[name]&.running? }
        end

        ProviderRestart::Result.new(
          plan: plan,
          events: events,
          failures: failures,
          stopped: stopped,
          started: started,
          blocked: blocked,
          available: available_providers
        )
      end

      # @api private
      def stop_restart_participants(plan, record:, failures:, stopped:)
        plan.stop_order.each do |name|
          provider = providers.fetch(name)

          unless provider.running?
            record.(
              ProviderRestart::Event.new(
                phase: :stop, provider: name, status: :skipped, details: {reason: :not_started}
              )
            )
            next
          end

          # Stop callbacks run against the still-registered components. The components
          # stay in the container afterwards so in-flight work can finish.
          begin
            provider.stop
          rescue Exception => exception # rubocop:disable Lint/RescueException
            failures << ProviderRestart::Failure.new(provider: name, phase: :stop, error: exception)

            record.(
              ProviderRestart::Event.new(
                phase: :stop, provider: name, status: :failed,
                details: {error: exception.class.name}
              )
            )
            next
          end

          stopped << name

          record.(ProviderRestart::Event.new(phase: :stop, provider: name, status: :ok))
        end
      end

      # @api private
      def start_restart_participants(plan, record:, failures:, started:, blocked:, failed_to_stop:)
        unavailable = failed_to_stop.dup

        plan.start_order.each do |name|
          provider = providers.fetch(name)

          if provider.running?
            record.(
              ProviderRestart::Event.new(
                phase: :start, provider: name, status: :skipped,
                details: {reason: :already_started}
              )
            )
            next
          end

          blockers = (provider.observed_dependencies & (unavailable + blocked)).uniq

          unless blockers.empty?
            blocked << name

            # The provider's old components were withdrawn only just before starting.
            # Since it cannot start, withdraw them now too: leaving components around
            # that belong to a layer which is not running would be misleading, and the
            # next successful restart starts the provider afresh.
            provider.reset

            record.(
              ProviderRestart::Event.new(
                phase: :start, provider: name, status: :blocked,
                details: {blocked_by: blockers.join(",")}
              )
            )
            next
          end

          # Withdraw the old components right before registering replacements. This is
          # the only point where currently registered components disappear, so anything
          # that resolved them earlier keeps a working reference until now.
          provider.reset

          begin
            provider.start
          rescue Exception => exception # rubocop:disable Lint/RescueException
            failures << ProviderRestart::Failure.new(provider: name, phase: :start, error: exception)
            unavailable << name

            record.(
              ProviderRestart::Event.new(
                phase: :start, provider: name, status: :failed,
                details: {error: exception.class.name}
              )
            )
            next
          end

          started << name

          record.(ProviderRestart::Event.new(phase: :start, provider: name, status: :ok))
        end
      end

      # Returns the names of providers that are started and usable.
      #
      # Providers outside the restart remain here untouched, and providers that failed or
      # were blocked are absent: this is what lets a caller see which layers still work.
      #
      # @return [Array<Symbol>]
      #
      # @api public
      def available_providers
        providers.each_value.filter_map { |provider| provider.name if provider.running? }
      end

      # Returns the provider that registered the given target container key, if any.
      #
      # @api private
      def provider_owning_key(key)
        key = key.to_s

        providers.each_value do |provider|
          return provider if provider.applied_keys.include?(key)
        end

        nil
      end

      # @api private
      def step_stack
        @step_stack ||= []
      end

      # @api private
      def note_dependency_on(dependency)
        current = active_provider

        return if current.nil? || dependency.nil?
        return if current.equal?(dependency)
        return unless dependency.running?

        current.add_dependency(dependency.name)
      end

      def with_provider(provider_name)
        require_provider_file(provider_name) unless providers.key?(provider_name)

        provider = providers[provider_name]

        raise ProviderNotFoundError, provider_name unless provider

        yield(provider)
      end

      def load_provider(path)
        name = Pathname(path).basename(RB_EXT).to_s.to_sym

        load_provider_file(path) unless providers.key?(name)

        self
      end

      def require_provider_file(name)
        provider_file = find_provider_file(name)

        load_provider_file(provider_file) if provider_file
      end

      # Evaluates a provider file, at most once for this registrar.
      #
      # Uses `load` rather than `require` so that a provider file is evaluated once per registrar
      # rather than once per process. Evaluating the file adds its provider to this registrar alone.
      # This allows for a container to be unloaded and reloaded, and its providers to be registered
      # again.
      #
      # Tracks loaded files because `load`, unlike `require`, will evaluate a file more than once.
      # A file registering a provider under some other name would otherwise be evaluated on every
      # lookup of its own name, and raise {ProviderAlreadyRegisteredError} the second time.
      def load_provider_file(path)
        path = path.to_s

        return if @loaded.include?(path)

        @loaded << path

        Kernel.load path
      end

      def find_provider_file(name)
        provider_files.detect { |file| File.basename(file, RB_EXT) == name.to_s }
      end
    end
  end
end
