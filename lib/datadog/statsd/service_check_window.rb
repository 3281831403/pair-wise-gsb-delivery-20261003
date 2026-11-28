# frozen_string_literal: true

module Datadog
  class Statsd
    # Optional short aggregation window for service checks.
    #
    # Every service check submission is currently appended to the sender queue.
    # Callers that poll a dependency (a periodic health probe, for instance)
    # often report the very same status over and over. This class debounces
    # those submissions for a short, configurable amount of time:
    #
    # * checks are grouped by source: the check name, the hostname and the
    #   actual set of tags written on the wire. The tag set is order
    #   insensitive, so two submissions carrying the same tags in a different
    #   order belong to the same source, while a different tag set (or a
    #   different hostname) is a different source;
    # * a repeated status for the same source replaces the pending check, so a
    #   run of identical statuses keeps only its most recent submission. The
    #   message and the timestamp are taken from that very submission as a
    #   whole, so they always belong to the same check;
    # * a status change always appends a new pending check, so genuine
    #   transitions are kept, in the order they happened.
    #
    # The window of a source is anchored at its first pending submission, so a
    # source that keeps reporting the same status is still emitted at least
    # once per window. Pending checks are handed over to the sink (the
    # forwarder) when their window expires or when they are explicitly
    # flushed, always in the order of the submission they were built from.
    class ServiceCheckWindow
      # Smallest delay used when waiting for the next deadline, so that a
      # deadline that is already due cannot make the sweeper spin.
      MIN_WAIT = 0.001

      # @param [Numeric] window length of the window in seconds
      # @param [#call] sink receives every serialized service check leaving the window
      # @param [#call, nil] clock overrides the monotonic clock, used by tests
      def initialize(window, sink:, clock: nil)
        unless window.is_a?(Numeric) && window > 0
          raise ArgumentError, 'service_check_window must be a positive number of seconds'
        end

        @window = window
        @sink = sink
        @clock = clock
        @pending = []
        @tails = {}
        @mutex = Mutex.new
        @condition = ConditionVariable.new
        @stopped = false
        @pid = Process.pid
        @thread = start_sweeper
      end

      # Record a service check submission for the given source.
      #
      # @param [Object] identity source identity, see {Serialization::ServiceCheckSerializer#identity}
      # @param [Object] status service check status
      # @param [String] message the already serialized service check
      def add(identity, status, message)
        @mutex.synchronize do
          reset_after_fork

          now = current_time
          emit_due(now)

          entry = @tails[identity]

          if entry && entry[:status] == status
            # Same status: keep the latest submission of this run only. The
            # message carries both the timestamp and the message of that very
            # submission, so replacing it wholesale keeps the pair consistent.
            # The check keeps its place in the queue and its deadline, so it is
            # still emitted within one window and unrelated sources are not
            # reordered by the update.
            entry[:message] = message
          else
            # First report, or a real transition: never merge it away.
            entry = {
              identity: identity,
              status: status,
              message: message,
              deadline: now + window,
            }
            @pending << entry
            @tails[identity] = entry
          end

          @condition.signal
        end
      end

      # Hand every pending check over to the sink, in submission order.
      def flush
        @mutex.synchronize do
          entries = take_all
          emit(entries)
          @condition.signal
        end
      end

      # Stop the expiry thread. Checks that were not flushed are dropped.
      def stop
        @mutex.synchronize do
          @stopped = true
          @condition.signal
        end

        @thread.join if @thread
        @thread = nil
      end

      private

      attr_reader :window
      attr_reader :sink

      def take_all
        entries = @pending
        @pending = []
        @tails = {}
        entries
      end

      # Hand over the checks whose window elapsed. Because the queue is kept in
      # submission order and deadlines are `first submission of the run +
      # window`, due checks are always a prefix of it: nothing can overtake an
      # older check, and no check is held longer than one window.
      def emit_due(now)
        return if @pending.empty?

        count = 0
        size = @pending.size
        while count < size && @pending[count][:deadline] <= now
          count += 1
        end

        return if count == 0

        due = @pending.shift(count)
        due.each do |entry|
          @tails.delete(entry[:identity]) if @tails[entry[:identity]].equal?(entry)
        end

        emit(due)
      end

      def emit(entries)
        return if entries.empty?

        entries.each { |entry| sink.call(entry[:message]) }
      end

      # A forked child must not send what the parent buffered, and its own
      # sweeper thread does not exist yet.
      def reset_after_fork
        return if Process.pid == @pid

        @pending = []
        @tails = {}
        @pid = Process.pid
        @thread = start_sweeper
      end

      def start_sweeper
        thread = Thread.new { sweep_loop }
        thread.name = 'Statsd Service Check Window' unless Gem::Version.new(RUBY_VERSION) < Gem::Version.new('2.3')
        thread
      rescue ThreadError
        # Without a companion thread, pending checks are still emitted on the
        # next submission or on an explicit flush; never hold up the caller.
        nil
      end

      def sweep_loop
        @mutex.synchronize do
          until @stopped
            begin
              emit_due(current_time)
            rescue StandardError
              # A failure while handing over a check must not kill the sweeper,
              # otherwise pending checks would only be released on an explicit
              # flush.
            end

            wait_for_next_deadline
          end
        end
      end

      def wait_for_next_deadline
        return if @stopped
        return @condition.wait(@mutex) if @pending.empty?

        timeout = @pending.first[:deadline] - current_time
        @condition.wait(@mutex, timeout > MIN_WAIT ? timeout : MIN_WAIT)
      end

      def current_time
        @clock ? @clock.call : Process.clock_gettime(Process::CLOCK_MONOTONIC)
      end
    end
  end
end
