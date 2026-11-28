# frozen_string_literal: true

module Dry
  module System
    # Value objects describing a partial (dependency-aware) provider restart.
    #
    # A {Plan} captures which providers take part in a restart and in which order they
    # will be stopped and started. A {Result} captures what actually happened, including
    # the order of the lifecycle actions, the errors raised along the way, and the
    # providers that are still available afterwards.
    #
    # @see Dry::System::ProviderRegistrar#restart
    # @see Dry::System::Container.restart
    #
    # @api public
    class ProviderRestart
      # A single lifecycle action performed as part of a restart.
      #
      # @api public
      class Event
        # @return [Symbol] the lifecycle step (`:stop` or `:start`)
        attr_reader :phase

        # @return [Symbol] the name of the provider
        attr_reader :provider

        # @return [Symbol] the outcome (`:ok`, `:failed`, `:skipped` or `:blocked`)
        attr_reader :status

        # @return [Hash] additional context, such as an error class or a blocking
        #   dependency
        attr_reader :details

        # @api private
        def initialize(phase:, provider:, status:, details: {})
          @phase = phase
          @provider = provider
          @status = status
          @details = details
        end

        # Returns a single-line, machine-readable representation of the event.
        #
        # Values are kept free of whitespace so that a log line can always be split
        # into `key=value` tokens, even while a maintenance action is in progress.
        #
        # @return [String]
        #
        # @api public
        def to_s
          parts = ["provider=#{provider}", "phase=#{phase}", "status=#{status}"]
          details.sort_by { |key, _| key.to_s }.each do |key, value|
            parts << "#{key}=#{value.to_s.gsub(/[[:space:]]+/, "_")}"
          end
          parts.join(" ")
        end

        # @return [Hash]
        #
        # @api public
        def to_h
          {provider: provider, phase: phase, status: status, details: details.dup}
        end

        # @api public
        def ==(other)
          other.is_a?(Event) &&
            other.phase == phase &&
            other.provider == provider &&
            other.status == status
        end
        alias_method :eql?, :==

        # @api public
        def hash
          [phase, provider, status].hash
        end
      end

      # An error raised while stopping or starting a provider.
      #
      # @api public
      class Failure
        # @return [Symbol] the name of the provider
        attr_reader :provider

        # @return [Symbol] the lifecycle step that failed (`:stop` or `:start`)
        attr_reader :phase

        # @return [Exception] the original error
        attr_reader :error

        # @api private
        def initialize(provider:, phase:, error:)
          @provider = provider
          @phase = phase
          @error = error
        end

        # @return [Hash]
        #
        # @api public
        def to_h
          {provider: provider, phase: phase, error: error.class.name, message: error.message}
        end
      end

      # The providers taking part in a restart, with the order in which they will be
      # stopped and started.
      #
      # @api public
      class Plan
        # @return [Array<Symbol>] the providers the restart was requested for
        attr_reader :requested

        # @return [Array<Symbol>] every provider taking part, in start order
        attr_reader :providers

        # @return [Array<Symbol>] the order in which providers will be stopped
        attr_reader :stop_order

        # @return [Array<Symbol>] the order in which providers will be started
        attr_reader :start_order

        # @return [Array<Symbol>] providers that are left running untouched
        attr_reader :untouched

        # @api private
        def initialize(requested:, stop_order:, start_order:, untouched:)
          @requested = requested
          @stop_order = stop_order
          @start_order = start_order
          @providers = start_order
          @untouched = untouched
        end

        # @param name [Symbol, String]
        #
        # @return [Boolean] whether the provider takes part in the restart
        #
        # @api public
        def include?(name)
          providers.include?(name.to_sym)
        end

        # @return [Hash]
        #
        # @api public
        def to_h
          {
            requested: requested,
            providers: providers,
            stop_order: stop_order,
            start_order: start_order,
            untouched: untouched
          }
        end
      end

      # The outcome of a restart.
      #
      # @api public
      class Result
        # @return [Dry::System::ProviderRestart::Plan]
        attr_reader :plan

        # @return [Array<Event>] every lifecycle action, in execution order
        attr_reader :events

        # @return [Array<Failure>] errors raised along the way
        attr_reader :failures

        # @return [Array<Symbol>] providers actually stopped, in order
        attr_reader :stopped

        # @return [Array<Symbol>] providers actually started, in order
        attr_reader :started

        # @return [Array<Symbol>] providers not started because a dependency did not start
        attr_reader :blocked

        # @return [Array<Symbol>] providers that are started and usable afterwards
        attr_reader :available

        # @api private
        def initialize(plan:, events:, failures:, stopped:, started:, blocked:, available:)
          @plan = plan
          @events = events
          @failures = failures
          @stopped = stopped
          @started = started
          @blocked = blocked
          @available = available
        end

        # @return [Boolean] whether every provider in the plan was restarted
        #
        # @api public
        def success?
          failures.empty?
        end
        alias_method :ok?, :success?

        # @return [Boolean] whether a provider failed to stop or start
        #
        # @api public
        def failure?
          !success?
        end

        # @return [Failure, nil] the first failure, if any
        #
        # @api public
        def failure
          failures.first
        end

        # @return [Exception, nil] the error of the first failure
        #
        # @api public
        def error
          failure&.error
        end

        # @return [Symbol, nil] the provider that failed first
        #
        # @api public
        def failed_provider
          failure&.provider
        end

        # @return [Symbol, nil] the lifecycle step that failed first
        #
        # @api public
        def failure_phase
          failure&.phase
        end

        # @return [Array<Symbol>] the providers the restart was requested for
        #
        # @api public
        def requested
          plan.requested
        end

        # @return [Array<Symbol>] every provider taking part, in start order
        #
        # @api public
        def providers
          plan.providers
        end

        # @return [Array<Symbol>] the planned stop order
        #
        # @api public
        def stop_order
          plan.stop_order
        end

        # @return [Array<Symbol>] the planned start order
        #
        # @api public
        def start_order
          plan.start_order
        end

        # @return [Array<Symbol>] providers left running untouched
        #
        # @api public
        def untouched
          plan.untouched
        end

        # @param name [Symbol, String]
        #
        # @return [Boolean] whether the provider is started and usable
        #
        # @api public
        def available?(name)
          available.include?(name.to_sym)
        end

        # @return [Boolean] whether the provider was left running untouched
        #
        # @api public
        def untouched?(name)
          untouched.include?(name.to_sym)
        end

        # Groups the executed events by provider.
        #
        # @return [Hash{Symbol => Array<Array(Symbol, Symbol)>}]
        #
        # @api public
        def trail
          events.each_with_object({}) { |event, trails|
            (trails[event.provider] ||= []) << [event.phase, event.status]
          }
        end

        # @return [Array<String>] one parseable line per executed event
        #
        # @api public
        def log
          events.map(&:to_s)
        end

        # @return [Hash]
        #
        # @api public
        def to_h
          {
            success: success?,
            requested: requested,
            providers: providers,
            stop_order: stop_order,
            start_order: start_order,
            untouched: untouched,
            stopped: stopped,
            started: started,
            blocked: blocked,
            available: available,
            events: events.map(&:to_h),
            failures: failures.map(&:to_h)
          }
        end

        # @api private
        def inspect
          "#<#{self.class.name} success=#{success?} stopped=#{stopped.inspect} " \
            "started=#{started.inspect} blocked=#{blocked.inspect} " \
            "available=#{available.inspect} untouched=#{untouched.inspect}>"
        end
      end
    end
  end
end