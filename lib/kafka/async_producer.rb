# frozen_string_literal: true

require "thread"

module Kafka

  # A Kafka producer that does all its work in the background so as to not block
  # the calling thread. Calls to {#deliver_messages} are asynchronous and return
  # immediately.
  #
  # In addition to this property it's possible to define automatic delivery
  # policies. These allow placing an upper bound on the number of buffered
  # messages and the time between message deliveries.
  #
  # * If `delivery_threshold` is set to a value _n_ higher than zero, the producer
  #   will automatically deliver its messages once its buffer size reaches _n_.
  # * If `delivery_interval` is set to a value _n_ higher than zero, the producer
  #   will automatically deliver its messages every _n_ seconds.
  #
  # By default, automatic delivery is disabled and you'll have to call
  # {#deliver_messages} manually.
  #
  # ## Buffer Overflow and Backpressure
  #
  # The calling thread communicates with the background thread doing the actual
  # work using a thread safe queue. While the background thread is busy delivering
  # messages, new messages will be buffered in the queue. In order to avoid
  # the queue growing uncontrollably in cases where the background thread gets
  # stuck or can't follow the pace of the calling thread, there's a maximum
  # number of messages that is allowed to be buffered. You can configure this
  # value by setting `max_queue_size`.
  #
  # If you produce messages faster than the background producer thread can
  # deliver them to Kafka you will eventually fill the producer's buffer. Once
  # this happens, the background thread will stop popping messages off the
  # queue until it can successfully deliver the buffered messages. The queue
  # will therefore grow in size, potentially hitting the `max_queue_size` limit.
  # Once this happens, calls to {#produce} will raise a {BufferOverflow} error.
  #
  # Depending on your use case you may want to slow down the rate of messages
  # being produced or perhaps halt your application completely until the
  # producer can deliver the buffered messages and clear the message queue.
  #
  # ## Example
  #
  #     producer = kafka.async_producer(
  #       # Keep at most 1.000 messages in the buffer before delivering:
  #       delivery_threshold: 1000,
  #
  #       # Deliver messages every 30 seconds:
  #       delivery_interval: 30,
  #     )
  #
  #     # There's no need to manually call #deliver_messages, it will happen
  #     # automatically in the background.
  #     producer.produce("hello", topic: "greetings")
  #
  #     # Remember to shut down the producer when you're done with it.
  #     producer.shutdown
  #
  class AsyncProducer
    # Initializes a new AsyncProducer.
    #
    # @param sync_producer [Kafka::Producer] the synchronous producer that should
    #   be used in the background.
    # @param max_queue_size [Integer] the maximum number of messages allowed in
    #   the queue.
    # @param delivery_threshold [Integer] if greater than zero, the number of
    #   buffered messages that will automatically trigger a delivery.
    # @param delivery_interval [Integer] if greater than zero, the number of
    #   seconds between automatic message deliveries.
    #
    def initialize(sync_producer:, max_queue_size: 1000, delivery_threshold: 0, delivery_interval: 0, max_retries: -1, retry_backoff: 0, instrumenter:, logger:)
      raise ArgumentError unless max_queue_size > 0
      raise ArgumentError unless delivery_threshold >= 0
      raise ArgumentError unless delivery_interval >= 0

      @queue = Queue.new
      @max_queue_size = max_queue_size
      @instrumenter = instrumenter
      @logger = TaggedLogger.new(logger)

      @worker = Worker.new(
        queue: @queue,
        producer: sync_producer,
        delivery_threshold: delivery_threshold,
        max_retries: max_retries,
        retry_backoff: retry_backoff,
        instrumenter: instrumenter,
        logger: logger
      )

      # The timer will no-op if the delivery interval is zero.
      @timer = Timer.new(queue: @queue, interval: delivery_interval)

      @thread_mutex = Mutex.new
    end

    # Produces a message to the specified topic.
    #
    # @see Kafka::Producer#produce
    # @param (see Kafka::Producer#produce)
    # @raise [BufferOverflow] if the message queue is full.
    # @return [nil]
    def produce(value, topic:, **options)
      # We want to fail fast if `topic` isn't a String
      topic = topic.to_str

      ensure_threads_running!

      if @queue.size >= @max_queue_size
        buffer_overflow topic,
                        "Cannot produce to #{topic}, max queue size (#{@max_queue_size} messages) reached"
      end

      args = [value, **options.merge(topic: topic)]
      @queue << [:produce, args]

      @instrumenter.instrument("enqueue_message.async_producer", {
        topic: topic,
        queue_size: @queue.size,
        max_queue_size: @max_queue_size,
      })

      nil
    end

    # Asynchronously delivers the buffered messages. This method will return
    # immediately and the actual work will be done in the background.
    #
    # @see Kafka::Producer#deliver_messages
    # @return [nil]
    def deliver_messages
      ensure_threads_running!

      @queue << [:deliver_messages, nil]

      nil
    end

    # Delivers the buffered messages and waits until the delivery has a
    # definite outcome.
    #
    # Unlike {#deliver_messages}, this method blocks the calling thread until
    # every message that entered the background queue _before_ this flush
    # request has either been successfully delivered or has failed to be
    # delivered. Messages enqueued after the flush request are not covered by
    # it and do not affect its outcome. When several threads call {#flush}
    # concurrently, the coverage boundary of each flush is determined by the
    # order in which the flush requests actually enter the background queue.
    #
    # A timed-out wait only ends that particular wait: the flush request stays
    # in the queue and will still be carried out by the background thread, so
    # no accepted message is ever delivered twice and the producer's state is
    # left untouched.
    #
    # If the background thread is shut down or crashes before it can process a
    # pending flush, the flush resolves to a {FlushResult} for which
    # {FlushResult#aborted?} is true, allowing waiters to distinguish
    # termination from successful or failed delivery.
    #
    # @param timeout [Numeric, nil] the maximum number of seconds to wait for
    #   the delivery outcome. If `nil`, waits indefinitely. When the timeout
    #   expires, a {FlushResult} for which {FlushResult#timed_out?} is true is
    #   returned.
    # @return [FlushResult] the outcome of the flush.
    def flush(timeout: nil)
      ensure_threads_running!

      token = FlushToken.new
      @queue << [:flush, token]

      token.wait(timeout)
    end

    # Shuts down the producer, releasing the network resources used. This
    # method will block until the buffered messages have been delivered.
    #
    # @see Kafka::Producer#shutdown
    # @return [nil]
    def shutdown
      ensure_threads_running!

      @timer_thread && @timer_thread.exit
      @queue << [:shutdown, nil]
      @worker_thread && @worker_thread.join

      nil
    end

    private

    def ensure_threads_running!
      return if worker_thread_alive? && timer_thread_alive?

      @thread_mutex.synchronize do
        @worker_thread = Thread.new { @worker.run } unless worker_thread_alive?
        @timer_thread = Thread.new { @timer.run } unless timer_thread_alive?
      end
    end

    def worker_thread_alive?
      !!@worker_thread && @worker_thread.alive?
    end

    def timer_thread_alive?
      !!@timer_thread && @timer_thread.alive?
    end

    def buffer_overflow(topic, message)
      @instrumenter.instrument("buffer_overflow.async_producer", {
        topic: topic,
      })

      raise BufferOverflow, message
    end

    # The outcome of an {AsyncProducer#flush} call.
    #
    # Exactly one of the predicates returns true:
    #
    # * {#delivered?} – every message covered by the flush was delivered.
    # * {#failed?} – delivering the covered messages failed; {#error} holds
    #   the delivery error. The messages are kept in the producer's buffer,
    #   just like an asynchronous delivery failure.
    # * {#aborted?} – the background thread terminated (shutdown or crash)
    #   before the flush could be carried out.
    # * {#timed_out?} – the wait timed out. This only ends the wait itself;
    #   the flush is still pending in the background queue.
    class FlushResult
      def initialize(status, error = nil)
        @status = status
        @error = error
      end

      # @return [Exception, nil] the delivery or termination error, if any.
      attr_reader :error

      def delivered?
        @status == :delivered
      end

      def failed?
        @status == :failed
      end

      def aborted?
        @status == :aborted
      end

      def timed_out?
        @status == :timeout
      end
    end

    # Internal: a synchronization token placed in the work queue by
    # {AsyncProducer#flush}. The worker thread resolves it once the delivery
    # of all messages enqueued before it has a definite outcome, or when the
    # worker terminates.
    class FlushToken
      def initialize
        @mutex = Mutex.new
        @condition = ConditionVariable.new
        @result = nil
      end

      # Resolves the token. Called at most once with effect; later
      # resolutions are ignored so a token can never change its outcome.
      #
      # @return [nil]
      def resolve!(result)
        @mutex.synchronize do
          if @result.nil?
            @result = result
            @condition.broadcast
          end
        end

        nil
      end

      # Waits for the token to be resolved, at most `timeout` seconds.
      # Timing out does not resolve or cancel the token.
      #
      # @return [FlushResult]
      def wait(timeout = nil)
        @mutex.synchronize do
          deadline = timeout.nil? ? nil : Process.clock_gettime(Process::CLOCK_MONOTONIC) + timeout

          while @result.nil?
            if deadline.nil?
              @condition.wait(@mutex)
            else
              remaining = deadline - Process.clock_gettime(Process::CLOCK_MONOTONIC)
              break if remaining <= 0

              @condition.wait(@mutex, remaining)
            end
          end

          @result || FlushResult.new(:timeout)
        end
      end
    end

    class Timer
      def initialize(interval:, queue:)
        @queue = queue
        @interval = interval
      end

      def run
        # Permanently sleep if the timer interval is zero.
        Thread.stop if @interval.zero?

        loop do
          sleep(@interval)
          @queue << [:deliver_messages, nil]
        end
      end
    end

    class Worker
      def initialize(queue:, producer:, delivery_threshold:, max_retries: -1, retry_backoff: 0, instrumenter:, logger:)
        @queue = queue
        @producer = producer
        @delivery_threshold = delivery_threshold
        @max_retries = max_retries
        @retry_backoff = retry_backoff
        @instrumenter = instrumenter
        @logger = TaggedLogger.new(logger)
      end

      def run
        @logger.push_tags(@producer.to_s)
        @logger.info "Starting async producer in the background..."

        do_loop
      rescue Exception => e
        @logger.error "Unexpected Kafka error #{e.class}: #{e.message}\n#{e.backtrace.join("\n")}"
        @logger.error "Async producer crashed!"

        # Unblock any pending flush waiters with a termination result.
        abort_pending_flushes(FlushResult.new(:aborted, e))
      ensure
        # Unblock flush waiters whose tokens were never processed, e.g.
        # tokens that were queued behind a shutdown request.
        abort_pending_flushes(FlushResult.new(:aborted))
        @producer.shutdown
        @logger.pop_tags
      end

      private

      def do_loop
        loop do
          begin
            operation, payload = @queue.pop

            case operation
            when :produce
              produce(payload[0], **payload[1])
              deliver_messages if threshold_reached?
            when :deliver_messages
              deliver_messages
            when :flush
              flush(payload)
            when :shutdown
              begin
                # Deliver any pending messages first.
                @producer.deliver_messages
              rescue Error => e
                @logger.error("Failed to deliver messages during shutdown: #{e.message}")

                @instrumenter.instrument("drop_messages.async_producer", {
                  message_count: @producer.buffer_size + @queue.size,
                })
              end

              # Stop the run loop.
              break
            else
              raise "Unknown operation #{operation.inspect}"
            end
          end
        end
      rescue Kafka::Error => e
        @logger.error "Unexpected Kafka error #{e.class}: #{e.message}\n#{e.backtrace.join("\n")}"
        @logger.info "Restarting in 10 seconds..."

        sleep 10
        retry
      end

      def produce(value, **kwargs)
        retries = 0
        begin
          @producer.produce(value, **kwargs)
        rescue BufferOverflow => e
          deliver_messages
          if @max_retries == -1
            retry
          elsif retries < @max_retries
            retries += 1
            sleep @retry_backoff**retries
            retry
          else
            @logger.error("Failed to asynchronously produce messages due to BufferOverflow")
            @instrumenter.instrument("error.async_producer", { error: e })
          end
        end
      end

      def deliver_messages
        @producer.deliver_messages
        nil
      rescue DeliveryFailed, ConnectionError => e
        # Failed to deliver messages -- nothing to do but log and try again later.
        @logger.error("Failed to asynchronously deliver messages: #{e.message}")
        @instrumenter.instrument("error.async_producer", { error: e })
        e
      end

      # Delivers the buffered messages and resolves the flush token with the
      # outcome, unblocking the thread that requested the flush. The token is
      # resolved exactly once, even if the worker crashes or retries while
      # carrying out the flush, so its waiter can never be left behind.
      def flush(token)
        error = deliver_messages
        token.resolve!(error.nil? ? FlushResult.new(:delivered) : FlushResult.new(:failed, error))
      rescue Exception => e
        token.resolve!(FlushResult.new(:failed, e))
        raise
      end

      # Resolves every flush token still sitting in the queue with a
      # termination result. Tokens are resolved at most once, so tokens that
      # were already resolved are unaffected.
      def abort_pending_flushes(result)
        loop do
          operation, payload =
            begin
              @queue.pop(true)
            rescue ThreadError
              break
            end

          payload.resolve!(result) if operation == :flush
        end
      end

      def threshold_reached?
        @delivery_threshold > 0 &&
          @producer.buffer_size >= @delivery_threshold
      end
    end
  end
end
