# frozen_string_literal: true

module Sidekiq
  # Result of an optional +push_bulk(..., receipt: true)+ call.
  #
  # A receipt keeps one entry per original input, including inputs that a
  # client middleware filtered out or that never reached Redis because a
  # previous batch raised. It answers two questions the plain jid Array
  # cannot:
  #
  # * which original input does this result belong to (see Entry#index), and
  # * how far did the input get (see Entry#status).
  #
  # The receipt is Enumerable and only holds the entries for inputs which
  # have been consumed from the (potentially lazy) args enumerator, so a
  # one-pass enumerator never has to be slurped into memory.
  class BulkReceipt
    include Enumerable

    # The payload went through client middleware and Redis accepted the
    # pipeline containing it. Entry#jid is the confirmed job id.
    CONFIRMED = :confirmed

    # A client middleware halted the push for this input. The entry keeps
    # no jid and nothing was sent to Redis.
    FILTERED = :filtered

    # The request carrying this input was built and sent, but the Redis
    # connection broke before a reply arrived. The job may or may not have
    # landed in Redis; the caller decides whether to retry. Entry#jid holds
    # the id the payload would have, so the job can be looked up first.
    UNKNOWN = :unknown

    # The input was never read from the args enumerator because an earlier
    # batch raised. It was never given a jid and nothing was sent.
    NOT_STARTED = :not_started

    # One input's outcome within a BulkReceipt.
    Entry = Struct.new(:index, :status, :jid, keyword_init: true) do
      def confirmed?
        status == CONFIRMED
      end

      def filtered?
        status == FILTERED
      end

      def unknown?
        status == UNKNOWN
      end

      def not_started?
        status == NOT_STARTED
      end
    end

    def initialize
      @entries = []
      @error = nil
    end

    # @return [Enumerator]
    def each(&block)
      @entries.each(&block)
    end

    # Entry for the input at the given zero-based position. Entries are
    # appended in input order as the args enumerator is consumed, so only
    # consumed positions are available.
    #
    # @return [Entry, nil]
    def [](index)
      @entries[index]
    end

    # Number of entries recorded so far.
    def size
      @entries.size
    end
    alias_method :length, :size

    # Jid of every confirmed input, in original input order. Positions of
    # filtered, unknown and not-started inputs stay +nil+, matching the
    # plain push_bulk return value for the inputs processed so far.
    #
    # @return [Array<String, nil>]
    def jids
      @entries.map { |entry| entry.status == CONFIRMED ? entry.jid : nil }
    end

    # Status of every recorded input, in original input order.
    #
    # @return [Array<Symbol>]
    def statuses
      @entries.map(&:status)
    end

    def confirmed?
      @error.nil?
    end

    # The exception that interrupted the bulk push, if any. When present,
    # later inputs are recorded as +not_started+ when they can be enumerated.
    #
    # @return [Exception, nil]
    attr_reader :error

    # @api private
    def record(index, status, jid = nil)
      @entries << Entry.new(index: index, status: status, jid: jid)
    end

    # Confirmation failed: a previously recorded input was sent inside a
    # pipeline whose reply never arrived. Only entries that were not
    # filtered out carry a jid to look up.
    #
    # @api private
    def mark_unknown!(index, jid)
      entry = @entries.find { |candidate| candidate.index == index }
      return unless entry && entry.status == CONFIRMED

      entry.status = UNKNOWN
      entry.jid = jid
    end

    # @api private
    def fail!(error)
      @error = error
      self
    end

    # Mark every input after the last consumed one as +not_started+ when the
    # total number of inputs is known (e.g. an Array).
    #
    # @api private
    def mark_remaining_not_started!(total_size)
      index = @entries.size
      while index < total_size
        @entries << Entry.new(index: index, status: NOT_STARTED, jid: nil)
        index += 1
      end
    end

    # Record one input the args enumerator never got to. Used while draining
    # a one-pass enumerator after a failed batch.
    #
    # @api private
    def record_not_started(index)
      @entries << Entry.new(index: index, status: NOT_STARTED, jid: nil)
    end
  end

  # Raised by +push_bulk(..., receipt: true)+ when a Redis error interrupts
  # a bulk push. Unlike a bare Redis error, it carries the partial receipt
  # so the caller can tell which inputs were confirmed, filtered or left in
  # an unknown state and decide what (if anything) to retry.
  class BulkPushError < ::StandardError
    def initialize(message, receipt)
      super(message)
      @receipt = receipt
    end

    # @return [BulkReceipt]
    attr_reader :receipt
  end
end
