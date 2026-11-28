# frozen_string_literal: true

module Datadog
  class Statsd
    # The SingleThreadSender is a sender synchronously buffering messages
    # in a `MessageBuffer`.
    # It is using current Process.PID to check it is the result of a recent fork
    # and it is reseting the MessageBuffer if that's the case.
    class SingleThreadSender
      def initialize(message_buffer, logger: nil, flush_interval: nil, queue_size: 1)
        @message_buffer = message_buffer
        @logger = logger
        @mx = Mutex.new
        @message_queue_size = queue_size
        @message_queue = []
        # Shared ledger of local outcomes; the message buffer records socket
        # write results on it while #flush hands back snapshots of it. A real
        # buffer exposes its own ledger; a double used in tests does not, so we
        # fall back to a private one (which simply stays empty).
        @receipt = adopt_buffer_receipt
        @flush_timer = if flush_interval
          # The periodic flush is a pure flush: it must not consume a receipt a
          # caller is about to ask for.
          Datadog::Statsd::Timer.new(flush_interval) { flush(sync: false) }
        else
          nil
        end
        # store the pid for which this sender has been created
        update_fork_pid
      end

      def add(message)
        @mx.synchronize {
          # we have just forked, meaning we have messages in the buffer that we should
          # not send, they belong to the parent process, let's clear the buffer.
          if forked?
            @message_buffer.reset
            @message_queue.clear
            @flush_timer.start if @flush_timer && @flush_timer.stop?
            update_fork_pid
          end

          @message_queue << message
          if @message_queue.size >= @message_queue_size
            drain_message_queue
          end
        }
      end

      # Flush the local message queue and buffer.
      #
      # @param [Boolean] sync kept for API symmetry with {Sender#flush}; this
      #   sender is always synchronous, so it does not change behaviour
      # @return [FlushReceipt, nil] the local outcomes of this flush when +sync+
      #   is true, otherwise +nil+
      def flush(sync: false)
        @mx.synchronize {
          drain_message_queue
          @message_buffer.flush

          sync ? @receipt.snapshot_and_reset : nil
        }
      end

      def start()
        @flush_timer.start if @flush_timer
      end

      def stop()
        @flush_timer.stop if @flush_timer
      end

      # Compatibility with `Sender`
      def rendez_vous()
      end

      private

      def drain_message_queue
        while msg = @message_queue.shift
          @message_buffer.add(msg)
        end
      end

      # Share the ledger the message buffer writes into. Only when the buffer is
      # really a MessageBuffer; RSpec doubles must not be written to.
      def adopt_buffer_receipt
        if @message_buffer.is_a?(MessageBuffer)
          receipt = @message_buffer.receipt
          unless receipt
            receipt = FlushReceipt.new
            @message_buffer.receipt = receipt
          end

          receipt
        else
          FlushReceipt.new
        end
      end

      # below are "fork management" methods to be able to clean the MessageBuffer
      # if it detects that it is running in a unknown PID.

      def forked?
        Process.pid != @fork_pid
      end

      def update_fork_pid
        @fork_pid = Process.pid
      end
    end
  end
end
