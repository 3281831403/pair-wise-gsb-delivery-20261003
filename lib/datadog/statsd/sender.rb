# frozen_string_literal: true

module Datadog
  class Statsd
    # Sender is using a companion thread to flush and pack messages
    # in a `MessageBuffer`.
    # The communication with this thread is done using a `Queue`.
    # If the thread is dead, it is starting a new one to avoid having a blocked
    # Sender with no companion thread to communicate with (most of the time, having
    # a dead companion thread means that a fork just happened and that we are
    # running in the child process).
    class Sender
      CLOSEABLE_QUEUES = Queue.instance_methods.include?(:close)

      # Queue marker used by #rendez_vous: a pure barrier that carries its own
      # reply queue. Distinct from the sender's reply-queue marker, which asks
      # for a receipt snapshot.
      Barrier = Struct.new(:reply_queue)

      def initialize(message_buffer, telemetry: nil, queue_size: UDP_DEFAULT_BUFFER_SIZE, logger: nil, flush_interval: nil, queue_class: Queue, thread_class: Thread)
        @message_buffer = message_buffer
        @telemetry = telemetry
        @queue_size = queue_size
        @logger = logger
        @mx = Mutex.new
        @queue_class = queue_class
        @thread_class = thread_class
        @done = false
        # Ledger of local outcomes: OS-accepted writes, write failures and
        # messages rejected by a full queue. A real buffer exposes its own ledger
        # so socket writes and queue drops land in the same object; doubles used
        # in unit tests do not, so we fall back to a private ledger.
        @receipt = adopt_buffer_receipt
        @flush_timer = if flush_interval
          # The periodic flush is a pure flush: it does not hand a receipt to
          # anyone, so it must not consume the local outcomes a caller is about
          # to ask for.
          Datadog::Statsd::Timer.new(flush_interval) { flush(sync: false) }
        else
          nil
        end
      end

      # Flush the message buffer.
      #
      # @param [Boolean] sync wait until everything queued before this call has
      #   been written (or rejected locally), and return the corresponding
      #   receipt
      # @return [FlushReceipt, nil] the local outcomes of this flush when +sync+
      #   is true, otherwise +nil+
      def flush(sync: false)
        # keep a copy around in case another thread is calling #stop while this method is running
        current_message_queue = message_queue

        # don't try to flush if there is no message_queue instantiated or
        # no companion thread running
        if !current_message_queue
          @logger.debug { "Statsd: can't flush: no message queue ready" } if @logger
          return nil
        end
        if !sender_thread.alive?
          @logger.debug { "Statsd: can't flush: no sender_thread alive" } if @logger
          return nil
        end

        current_message_queue.push(:flush)
        return nil unless sync

        # The per-thread reply queue doubles as the rendez-vous marker: when the
        # companion thread reaches it, the flush command before it has already
        # run, so the local outcomes are complete. It hands back the snapshot
        # through this queue; anything submitted afterwards stays out of it.
        queue = sync_queue
        current_message_queue.push(queue)
        queue.pop
      end

      # Wait until the companion thread has processed everything queued so far,
      # without flushing the buffer or consuming a receipt.
      def rendez_vous
        # could happen if #start hasn't be called
        return unless message_queue

        # A Barrier carries its own reply queue and asks for no snapshot.
        reply_queue = sync_queue
        message_queue.push(Barrier.new(reply_queue))
        reply_queue.pop
      end

      private

      # Per-thread reply queue, reused across synchronous flushes and barriers.
      # Reusing it keeps the steady-state flush path allocation free apart from
      # the receipt snapshot itself.
      def sync_queue
        @thread_class.current[:statsd_sync_queue] ||= @queue_class.new
      end

      public

      def add(message)
        raise ArgumentError, 'Start sender first' unless message_queue

        # if the thread does not exist, we assume we are running in a forked process,
        # empty the message queue and message buffers (these messages belong to
        # the parent process) and spawn a new companion thread.
        if sender_thread.nil? || !sender_thread.alive?
          @mx.synchronize {
            # an attempt was previously made to start the sender thread but failed.
            # skipping re-start
            return if @done
            # a call from another thread has already re-created
            # the companion thread before this one acquired the lock
            break if sender_thread.alive?
            @logger.debug { "Statsd: companion thread is dead, re-creating one" } if @logger

            message_queue.close if CLOSEABLE_QUEUES
            @message_queue = nil
            message_buffer.reset
            start
            @flush_timer.start if @flush_timer && @flush_timer.stop?
          }
        end

        if message_queue.length <= @queue_size
          message_queue << message
        else
          bytesize = message.respond_to?(:bytesize) ? message.bytesize : 0
          @telemetry.dropped_queue(packets: 1, bytes: bytesize) if @telemetry
          # A full local queue means the message never reached the socket, so it
          # is tracked independently from OS acceptances and write failures.
          @receipt.record_queue_drop(bytesize)
        end
      end

      # The shared local-outcome ledger. The message buffer records socket
      # write outcomes on it; the sender records queue-full rejections.
      attr_reader :receipt

      def start
        raise ArgumentError, 'Sender already started' if message_queue

        # initialize a new message queue for the background thread
        @message_queue = @queue_class.new
        begin
          # start background thread
          @sender_thread = @thread_class.new(&method(:send_loop))
          @sender_thread.name = "Statsd Sender" unless Gem::Version.new(RUBY_VERSION) < Gem::Version.new('2.3')
        rescue ThreadError => e
          @logger.debug { "Statsd: Failed to start sender thread: #{e.message}" } if @logger
          @mx.synchronize { @done = true }
        end

        @flush_timer.start if @flush_timer
      end

      if CLOSEABLE_QUEUES
        # when calling stop, make sure that no other threads is trying
        # to close the sender nor trying to continue to `#add` more message
        # into the sender.
        def stop(join_worker: true)
          @flush_timer.stop if @flush_timer

          message_queue = @message_queue
          message_queue.close if message_queue

          sender_thread = @sender_thread
          sender_thread.join if sender_thread && join_worker
        end
      else
        # when calling stop, make sure that no other threads is trying
        # to close the sender nor trying to continue to `#add` more message
        # into the sender.
        def stop(join_worker: true)
          @flush_timer.stop if @flush_timer

          message_queue = @message_queue
          message_queue << :close if message_queue

          sender_thread = @sender_thread
          sender_thread.join if sender_thread && join_worker
        end
      end

      private

      attr_reader :message_buffer
      attr_reader :message_queue
      attr_reader :sender_thread

      if CLOSEABLE_QUEUES
        def send_loop
          until (message = message_queue.pop).nil? && message_queue.closed?
            # skip if message is nil, e.g. when message_queue
            # is empty and closed
            next unless message

            dispatch(message)
          end

          @message_queue = nil
          @sender_thread = nil
        end
      else
        def send_loop
          loop do
            message = message_queue.pop

            next unless message

            break if message == :close

            dispatch(message)
          end

          @message_queue = nil
          @sender_thread = nil
        end
      end

      # Handle one queue entry. A Queue marker means "the flush command just
      # before this point is done; hand the caller the local-outcome snapshot".
      # A Barrier is a pure barrier: the caller ignores the reply, so no snapshot
      # is allocated. Any reply is always pushed, even if handling a payload
      # raised, so a synchronous caller can never hang.
      def dispatch(message)
        case message
        when :flush
          message_buffer.flush
        when @queue_class
          message.push(@receipt.snapshot_and_reset)
        when Barrier
          message.reply_queue.push(:go_on)
        else
          message_buffer.add(message)
        end
      rescue StandardError => boom
        @logger.error { "Statsd: sender loop error: #{boom.class} #{boom}" } if @logger
        # Never leave a synchronous caller waiting forever: answer its queue and
        # move on to the next message.
        case message
        when @queue_class
          message.push(nil)
        when Barrier
          message.reply_queue.push(:go_on)
        end
      end

      # Share the ledger the message buffer writes into. Only do this when the
      # buffer really is a MessageBuffer; RSpec doubles from the unit tests do
      # not expose a receipt and must not be written to.
      def adopt_buffer_receipt
        if message_buffer.is_a?(MessageBuffer)
          receipt = message_buffer.receipt
          unless receipt
            receipt = FlushReceipt.new
            message_buffer.receipt = receipt
          end

          receipt
        else
          FlushReceipt.new
        end
      end
    end
  end
end
