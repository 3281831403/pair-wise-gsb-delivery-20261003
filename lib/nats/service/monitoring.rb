# frozen_string_literal: true

require "json"

module NATS
  class Service
    class Monitoring
      DEFAULT_PREFIX = "$SRV"

      VERBS = {
        ping: "PING",
        info: "INFO",
        stats: "STATS"
      }.freeze

      TYPES = {
        ping: "io.nats.micro.v1.ping_response",
        info: "io.nats.micro.v1.info_response",
        stats: "io.nats.micro.v1.stats_response"
      }.freeze

      # Serializes the lazy creation of the coordination state, so that a
      # Monitoring built with .allocate (without #initialize) still stops
      # safely from several threads.
      STATE_LOCK = Mutex.new

      # A mutex and its condition variable, guarding the stop state.
      State = Struct.new(:mutex, :cond)

      attr_reader :service, :prefix

      def initialize(service, prefix = nil)
        @service = service
        @prefix = prefix || DEFAULT_PREFIX

        @errors = {}
        @stopping = false
        @state = build_state

        setup_monitors
      end

      # Drains every monitor that has not been drained yet.
      #
      # Each monitor is drained on its own: when one drain raises, the
      # error is recorded against that monitor and the remaining monitors
      # are still drained in the same round. Returns a Hash of the monitors
      # whose drain is still unfinished after this round, keyed by the
      # monitor subscription, so the caller can tell every unfinished drain
      # apart and see the error of each one.
      #
      # A failed monitor stays pending, so calling #stop again drains only
      # the monitors that have not finished and never sends another command
      # to one that already did. A stop that runs while another stop is
      # still draining waits for that round and observes the same result,
      # instead of draining a monitor that is already being drained.
      def stop
        pending = nil

        state.mutex.synchronize do
          if @stopping
            # Another thread owns this round: wait for it to finish and
            # observe its result, never draining its monitors.
            state.cond.wait(state.mutex) while @stopping
            return @errors.dup
          end
          return @errors.dup if @monitors.nil?

          @stopping = true
          # Snapshot the pending monitors while the round is claimed, so a
          # failed one stays for a later retry while a finished one does
          # not get a second command.
          pending = @monitors.dup
        end

        begin
          pending.each { |monitor| drain(monitor) }
        ensure
          state.mutex.synchronize do
            @stopping = false
            # Once nothing is pending, a later stop is a no-op instead of
            # draining the finished subscriptions again.
            @monitors = nil if @monitors&.empty?

            state.cond.broadcast
          end
        end

        errors
      end

      # Errors of the drains that have not completed yet, keyed by their
      # monitor subscription. Each failing monitor keeps its own error, so
      # two failures can never overwrite one another.
      def errors
        state.mutex.synchronize { @errors.dup }
      end

      # The monitors whose drain has not completed yet, in subscription
      # order. Empty once every monitor has been drained.
      def pending
        state.mutex.synchronize { (@monitors || []).dup }
      end

      def stopped?
        state.mutex.synchronize { @monitors.nil? }
      end
      alias_method :stopped, :stopped?

      # Whether a stop round is currently draining the pending monitors.
      # A concurrent stop waits while this is true.
      def stopping?
        state.mutex.synchronize { !!@stopping }
      end

      private

      # Lazily builds the mutex and condition variable, so that the
      # coordination state exists even when #initialize was skipped.
      def state
        @state || STATE_LOCK.synchronize { @state ||= build_state }
      end

      def build_state
        @errors ||= {}
        State.new(Mutex.new, ConditionVariable.new)
      end

      # Drains a single monitor. A finished monitor is removed from the
      # pending list and its stale error cleared; a failed one keeps its
      # error so the caller can observe and later retry it.
      def drain(monitor)
        service.client.send(:drain_sub, monitor)

        state.mutex.synchronize do
          @monitors&.delete(monitor)
          @errors.delete(monitor)
        end
      rescue => error
        state.mutex.synchronize { @errors[monitor] = error }
      end

      def setup_monitors
        @monitors = []

        ping
        info
        stats
      end

      def ping
        monitor(:ping) do
          {
            type: TYPES[:ping],
            **service.status.basic
          }
        end
      end

      def info
        monitor(:info) do
          {
            type: TYPES[:info],
            **service.status.info
          }
        end
      end

      def stats
        monitor(:stats) do
          {
            type: TYPES[:stats],
            **service.status.stats
          }
        end
      end

      def monitor(verb, &block)
        subjects(verb).map do |subject|
          @monitors << subscribe_monitor(subject, block)
        end
      end

      def subscribe_monitor(subject, block)
        service.client.subscribe(subject) do |message|
          message.respond(block.call.to_json)
        end
      rescue => error
        service.stop(error)
        raise error
      end

      def subjects(verb)
        [
          "#{prefix}.#{VERBS[verb]}",
          "#{prefix}.#{VERBS[verb]}.#{service.name}",
          "#{prefix}.#{VERBS[verb]}.#{service.name}.#{service.id}"
        ]
      end
    end
  end
end
