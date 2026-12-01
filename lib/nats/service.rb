# frozen_string_literal: true

require "monitor"

require_relative "service/group"
require_relative "service/endpoint"
require_relative "service/errors"

require_relative "service/validator"
require_relative "service/callbacks"
require_relative "service/monitoring"
require_relative "service/status"
require_relative "service/stats"

module NATS
  class Service
    include MonitorMixin

    DEFAULT_QUEUE = "q"

    attr_reader :client, :name, :id, :version, :description, :metadata, :queue
    attr_reader :monitoring, :status, :callbacks, :groups, :endpoints

    def initialize(client, options)
      super()
      validate(options)

      setup_options(options)
      setup_internals(client)
    end

    def on_stats(&block)
      callbacks.register(:stats, &block)
    end

    def on_stop(&block)
      callbacks.register(:stop, &block)
    end

    def stopped?
      synchronize { !!@stopped }
    end

    # Stops the service by draining its monitoring subscriptions and its
    # endpoints.
    #
    # Every unfinished monitor drain is reported in the returned Hash,
    # keyed by the monitor subscription, even when another drain failed: a
    # failing monitor does not abort the round, so every drain that can
    # complete this round does. Calling stop again retries only the
    # monitors that are still unfinished, without sending another command
    # to a subscription that already finished. A stop that runs while
    # another stop is in progress waits for that round and observes the
    # same result instead of draining any subscription again.
    #
    # The :stop callback is invoked once, on the first stop, with the error
    # passed by the caller if any.
    def stop(error = nil)
      synchronize do
        if @stopping
          return @stop_result.dup if @stop_thread == Thread.current

          # Another thread owns this round: wait for it and observe the
          # shared result instead of draining any subscription again.
          @stop_waiters += 1
          begin
            @stop_cond.wait_while { @stopping }
          ensure
            @stop_waiters -= 1
          end
          return @stop_result.dup
        end

        # Every subscription already drained in an earlier round: report
        # that round's result instead of draining again.
        return @stop_result.dup if @stopped && @stop_complete

        @stopping = true
        @stop_thread = Thread.current
      end

      begin
        # Monitoring#stop drains each pending monitor on its own and
        # reports the ones that did not finish, so a single failure does
        # not abort the round and a retry only touches unfinished
        # monitors.
        drain_errors = monitoring&.stop || {}
        endpoints&.each(&:stop)

        synchronize do
          # Record the drain result before running the callback, so a
          # waiting stop observes it even when the callback raises.
          @stop_result = drain_errors.dup
          @stop_complete = drain_errors.empty?

          unless @stop_callback_called
            @stop_callback_called = true
            callbacks&.call(:stop, error)
          end
        end
      ensure
        # The service counts as stopped even when the :stop callback
        # raises, so a failing callback never leaves it half-stopped.
        synchronize do
          @stopped = true
          @stopping = false
          @stop_thread = nil
          @stop_cond.broadcast
        end
      end

      @stop_result.dup
    end

    # Whether a stop round is currently draining this service.
    def stopping?
      synchronize { !!@stopping }
    end

    # Number of stop calls waiting for the round in progress to finish.
    def stop_waiters
      synchronize { @stop_waiters }
    end

    def reset
      endpoints.each(&:reset)
    end

    def info
      status.info
    end

    def stats
      status.stats
    end

    def service
      self
    end

    def subject
      nil
    end

    private

    def validate(options)
      Validator.validate(options.slice(:name, :version, :queue))
    end

    def setup_options(options)
      @name = options[:name]
      @version = options[:version]
      @description = options[:description]
      @metadata = options[:metadata].freeze
      @queue = options[:queue] || DEFAULT_QUEUE
    end

    def setup_internals(client)
      @client = client
      @id = NATS::NUID.next

      @monitoring = Monitoring.new(self)
      @status = Status.new(self)
      @callbacks = Callbacks.new(self)

      @groups = Groups.new(self)
      @endpoints = Endpoints.new(self)

      @stopped = false
      @stopping = false
      @stop_thread = nil
      @stop_waiters = 0
      @stop_result = {}
      @stop_complete = false
      @stop_callback_called = false
      @stop_cond = new_cond
    end
  end

  class Services < NATS::Utils::List
    attr_reader :client

    def initialize(client)
      @client = client
      super
    end

    def add(options)
      client.synchronize do
        service = NATS::Service.new(client, options)
        insert(service)

        service
      end
    end
  end
end
