# frozen_string_literal: true

module Shoryuken
  # Processes SQS messages by invoking the appropriate worker.
  # Handles middleware chain execution and exception handling.
  class Processor
    include Util

    # @return [String] the queue name
    attr_reader :queue

    # @return [Aws::SQS::Types::Message, Array<Aws::SQS::Types::Message>] the message or batch
    attr_reader :sqs_msg

    # Processes a message from a queue
    #
    # @param queue [String] the queue name
    # @param sqs_msg [Aws::SQS::Types::Message, Array<Aws::SQS::Types::Message>] the message or batch
    # @return [Object] the result of the worker's perform method
    def self.process(queue, sqs_msg)
      new(queue, sqs_msg).process
    end

    # Initializes a new Processor
    #
    # @param queue [String] the queue name
    # @param sqs_msg [Aws::SQS::Types::Message, Array<Aws::SQS::Types::Message>] the message or batch
    def initialize(queue, sqs_msg)
      @queue   = queue
      @sqs_msg = sqs_msg
    end

    # Processes the message through the middleware chain and worker
    #
    # When the body fails to parse and the queue the message came from declared a parse_error_handler at receive time,
    # the handler is invoked with the error instead of the worker. Otherwise a parse error follows the normal exception
    # path.
    #
    # @return [Object] the result of the worker's perform method, or the parse error handler's result when parsing failed
    def process
      scheduler = Fiber.scheduler

      worker_perform = proc do
        return logger.error { "No worker found for #{queue}" } unless worker

        return handle_parse_failure unless parsed_body_success?

        Shoryuken::Logging.with_context("#{worker_name(worker.class, sqs_msg, body)}/#{queue}/#{sqs_msg.message_id}") do
          worker.class.server_middleware.invoke(worker, queue, sqs_msg, body) do
            worker.perform(sqs_msg, body)
          end
        end
      end

      if Shoryuken.enable_reloading
        Shoryuken.reloader.call do
          worker_perform.call
        end
      else
        worker_perform.call
      end
    rescue Exception => e
      Array(Shoryuken.exception_handlers).each { |handler| handler.call(e, queue, sqs_msg) }

      raise
    ensure
      restore_fiber_scheduler(scheduler)
    end

    private

    # Sets back the Fiber scheduler of the thread when the job left another one set: the next job on this pooled thread
    # would run under it, and Async's `Sync` would wait on a scheduler that never runs
    #
    # @param scheduler [Object, nil] the scheduler set before the job
    # @return [void]
    def restore_fiber_scheduler(scheduler)
      return if Fiber.scheduler.equal?(scheduler)

      logger.warn { "A job on #{queue} left a Fiber scheduler set; Shoryuken set back the previous one after the job" }
      Fiber.set_scheduler(scheduler)
    end

    # Handles a body that failed to parse. When the queue the message came from declared a parse_error_handler at
    # receive time, the handler owns the failure: it is called with the error and the message, and the worker is never
    # invoked. Because the handler is taken from the message's receive-time snapshot, the failure is always attributed
    # to the actual source queue, even when several queues share the worker class and another queue's message parses
    # fine. With no handler the parse error follows the normal exception path (exception handlers + re-raise).
    #
    # @return [Object, nil] the handler's result, or nil when there is no handler and the error was re-raised
    def handle_parse_failure
      handler = BodyParser.parse_error_handler_for(single_sqs_msg)

      raise @parse_error unless handler

      handler.call(@parse_error, single_sqs_msg)
    end

    # The message whose body is parsed. For a batch this is the first message: a parse failure aborts the whole batch
    # and all its messages share the same source queue, hence the same receive-time rules.
    #
    # @return [Shoryuken::Message]
    def single_sqs_msg
      sqs_msg.is_a?(Array) ? sqs_msg.first : sqs_msg
    end

    # Parses the body(ies), remembering whether parsing succeeded so a failure can be routed to the source queue's
    # parse_error_handler instead of reaching the worker
    #
    # @return [Boolean] true when every body parsed, false when parsing raised
    def parsed_body_success?
      body
      true
    rescue Exception => e # rubocop:disable Lint/SuppressedException
      @parse_error = e
      false
    end

    # Fetches the worker instance for processing
    #
    # @return [Object, nil] the worker instance or nil if not found
    def worker
      @_worker ||= Shoryuken.worker_registry.fetch_worker(queue, sqs_msg)
    end

    # Returns the worker class
    #
    # @return [Class] the worker class
    def worker_class
      worker.class
    end

    # Parses the message body or bodies for batch processing
    #
    # @return [Object, Array<Object>] the parsed body or array of bodies
    def body
      return @_body if defined?(@_body)

      @_body = sqs_msg.is_a?(Array) ? sqs_msg.map(&method(:parse_body)) : parse_body(sqs_msg)
    end

    # Parses a single message body
    #
    # @param sqs_msg [Aws::SQS::Types::Message] the message to parse
    # @return [Object] the parsed message body
    def parse_body(sqs_msg)
      BodyParser.parse(worker_class, sqs_msg)
    end
  end
end
