# frozen_string_literal: true

module Shoryuken
  # Parses SQS message bodies according to the rules that were in effect when each message was received. Supports JSON
  # parsing, text extraction, custom Procs, and any object that responds to parse or load methods.
  #
  # The parser is resolved per message: a {Shoryuken::QueueParsingRegistry per-queue rule} snapped onto the message at
  # receive time wins; when the message carries none, the worker class's `body_parser` option applies. This keeps an
  # already received message on its original rules even when the queue is reconfigured before the message is parsed.
  class BodyParser
    class << self
      # Parses the body of an SQS message according to the per-queue rules snapped onto the message at receive time,
      # falling back to the worker's body_parser option when the queue declared none
      #
      # @param worker_class [Class] the worker class with shoryuken options
      # @param sqs_msg [Shoryuken::Message] the SQS message to parse
      # @return [Object] the parsed message body
      def parse(worker_class, sqs_msg)
        body_parser = resolve_body_parser(worker_class, sqs_msg)

        parse_with(body_parser, sqs_msg)
      end

      # Resolves the body parser that applies to a message: the per-queue parser stored on the message at receive time,
      # or the worker class option when the queue declared no parser of its own
      #
      # @api private
      # @param worker_class [Class] the worker class with shoryuken options
      # @param sqs_msg [Shoryuken::Message] the SQS message to parse
      # @return [Symbol, Proc, #parse, #load, nil] the resolved body parser
      def resolve_body_parser(worker_class, sqs_msg)
        per_queue = sqs_msg.respond_to?(:parsing_rules) ? sqs_msg.parsing_rules : nil

        if per_queue && !per_queue.body_parser.nil?
          per_queue.body_parser
        else
          worker_class.get_shoryuken_options['body_parser']
        end
      end

      # Returns the parse failure handler snapped onto a message at receive time, or nil when the queue declared none
      # and the error should follow Shoryuken's normal exception handling
      #
      # @api private
      # @param sqs_msg [Shoryuken::Message] the SQS message that failed to parse
      # @return [#call, nil] a callable invoked with `(error, sqs_msg)`
      def parse_error_handler_for(sqs_msg)
        return nil unless sqs_msg.respond_to?(:parsing_rules)

        sqs_msg.parsing_rules&.parse_error_handler
      end

      private

      # Applies one body parser to a message
      #
      # @param body_parser [Symbol, Proc, #parse, #load, nil] the parser to use
      # @param sqs_msg [Shoryuken::Message] the message whose body is parsed
      # @return [Object] the parsed body
      def parse_with(body_parser, sqs_msg)
        case body_parser
        when :json
          JSON.parse(sqs_msg.body)
        when Proc
          body_parser.call(sqs_msg)
        when :text, nil
          sqs_msg.body
        else
          if body_parser.respond_to?(:parse)
            # JSON.parse
            body_parser.parse(sqs_msg.body)
          elsif body_parser.respond_to?(:load)
            # see https://github.com/ruby-shoryuken/shoryuken/pull/91
            # JSON.load
            body_parser.load(sqs_msg.body)
          end
        end
      end
    end
  end
end
