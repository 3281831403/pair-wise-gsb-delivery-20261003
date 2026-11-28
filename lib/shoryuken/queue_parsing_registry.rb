# frozen_string_literal: true

module Shoryuken
  # Holds the per-queue body parsing rules that snap onto a message the moment Shoryuken receives it from SQS.
  #
  # A single worker class can serve several queues. Each queue may declare its own `body_parser` and its own
  # `parse_error_handler`, independently of the worker class options and of the other queues the class is registered
  # for. The rules are resolved once, when the message is received ({Shoryuken::Fetcher}), and stored on the
  # {Shoryuken::Message} itself: later reconfiguring or removing a queue - while an already received message is still
  # waiting in the dispatch/processing pipeline - does not change how that message is parsed or how a parse failure is
  # handled. Queues without an entry fall back to the worker class's `body_parser` option.
  #
  # The registry is thread-safe: configuration changes (rare, usually from an admin action or a code reload) run
  # concurrently with fetches from the polling threads.
  #
  # @example Giving one queue JSON parsing while another keeps the class default
  #   Shoryuken.queue_parsing_options('events', body_parser: :json)
  #
  # @example Routing parse failures of one queue to a custom handler
  #   Shoryuken.queue_parsing_options('events', parse_error_handler: ->(error, sqs_msg) { ... })
  class QueueParsingRegistry
    # Keys this registry understands, in their string form
    VALID_KEYS = %w[body_parser parse_error_handler].freeze

    # The per-queue rules. Both members are nil when the queue falls back to the worker class options.
    #
    # `body_parser` is the parser the queue declared (`:json`, `:text`, a Proc called with the message, or an object
    # responding to `parse`/`load`); `parse_error_handler` is a callable invoked with `(error, sqs_msg)` when parsing
    # a message of this queue raises, or nil to let the error follow Shoryuken's normal exception handling.
    Options = Struct.new(:body_parser, :parse_error_handler, keyword_init: true)

    def initialize
      @mutex = Mutex.new
      @options = {}
    end

    # Declares (or replaces) the parsing rules of one queue. A non-nil value sets that key's override; a nil value
    # removes it so the worker class default applies again. Reconfiguring one key never touches the other one.
    #
    # @param queue [String, Symbol] the queue name
    # @param options [Hash] the per-queue rules
    # @option options [Symbol, Proc, #parse, #load, nil] :body_parser how message bodies of this queue are parsed
    # @option options [#call, nil] :parse_error_handler callable invoked with `(error, sqs_msg)` on a parse failure
    # @return [Options, nil] the rules now stored for the queue, or nil when no override remains
    # @raise [ArgumentError] when an unknown option key is given
    def configure(queue, **options)
      unknown = options.keys.map(&:to_s) - VALID_KEYS
      raise ArgumentError, "Unknown queue parsing option(s): #{unknown.join(', ')}" unless unknown.empty?

      queue = queue.to_s
      # Keep symbol keys: Struct#to_h below is keyed by symbols, so string keys would never match (a delete would
      # miss the existing member and a set would add a duplicate key that Struct reconstruction ignores)
      symbol_options = options.transform_keys(&:to_sym)

      @mutex.synchronize do
        merged = (@options[queue] || Options.new).to_h

        symbol_options.each do |key, value|
          # A nil value removes the override; a non-nil value sets it. Keys not passed simply stay untouched.
          value.nil? ? merged.delete(key) : (merged[key] = value)
        end

        # Struct#to_h keeps nil-valued members; drop them so an unset override is not rebuilt, and remove the entry
        # entirely when no override remains, letting the worker class options apply again
        merged = merged.compact
        @options.delete(queue)
        @options[queue] = Options.new(**merged) unless merged.empty?
      end
    end

    # Removes every per-queue rule, so all queues fall back to their worker class options again
    #
    # @return [void]
    def clear
      @mutex.synchronize { @options.clear }
    end

    # Returns a frozen snapshot of the rules declared for a queue. The snapshot is detached from the registry, so a
    # later {#configure} call never mutates a message that already captured its rules at receive time.
    #
    # @param queue [String, Symbol] the queue name
    # @return [Options, nil] the rules for the queue, or nil when the queue has no per-queue rules
    def [](queue)
      @mutex.synchronize { @options[queue.to_s]&.dup&.freeze }
    end
  end
end
