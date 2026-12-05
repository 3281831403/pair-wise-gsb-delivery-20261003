# frozen_string_literal: true

module Dalli
  ##
  # Tracks what became of each operation in a Client#quiet block that asked
  # for a receipt (see Client#quiet's +receipt:+ option).
  #
  # A quiet write's success sends no reply, so nothing about an operation is
  # known when it returns. What settles an operation:
  #
  # - an error reply. memcached answers a failed quiet command, copying the
  #   request's opaque token into the reply, which names the failed operation
  #   exactly. (Without it the failure couldn't be placed: with successes
  #   silent, the first error reply isn't necessarily the first request's.)
  # - the batch's end. The noop that drains the batch is answered (MN) only
  #   after memcached has answered everything sent before it, so an operation
  #   with no error reply by then was applied.
  # - the connection closing. An operation with no conclusion by then may or
  #   may not have been applied: it is inconclusive, never confirmed.
  #
  # Reading a receipt is local: it never waits on or reads the connection, so
  # inspecting one batch's receipt can't consume the next batch's replies.
  # The replies that settle a receipt are read by whichever thread drains the
  # connection, so every transition and read runs under the receipt's lock.
  #
  # Keys are the validated keys sent to the server: namespaced when the
  # client has a namespace, digested when too long for memcached.
  ##
  class QuietReceipt
    # Why an operation failed: the status memcached rejected it with, such as
    # "NS" (not stored) for an add that lost to an existing key
    class Failure
      attr_reader :code

      def initialize(code)
        @code = code
      end

      def to_s
        "memcached rejected the quiet operation: #{code}"
      end
      alias message to_s

      def inspect
        "#<#{self.class.name} #{code}>"
      end

      def ==(other)
        other.is_a?(Failure) && other.code == code
      end
      alias eql? ==

      def hash
        code.hash
      end
    end

    # One registered operation. Settled exactly once, from :pending to one of
    # :confirmed, :failed or :inconclusive. state and failure are read only
    # under the receipt's lock, so they don't take it themselves.
    class Entry
      def initialize(lock)
        @lock = lock
        @state = :pending
        @failure = nil
      end

      attr_reader :state, :failure

      def confirm!
        @lock.synchronize { @state = :confirmed if @state == :pending }
      end

      def fail!(code)
        @lock.synchronize do
          next unless @state == :pending

          @state = :failed
          @failure = Failure.new(code)
        end
      end

      def inconclusive!
        @lock.synchronize { @state = :inconclusive if @state == :pending }
      end
    end
    private_constant :Entry

    def initialize
      @lock = Mutex.new
      @entries = {}
    end

    # Keys whose operations the server confirmed: the batch's end arrived
    # with no error reply for them
    def confirmed
      keys_in_state(:confirmed)
    end

    # Keys whose operations the server rejected, mapped to their Failure
    def failed
      @lock.synchronize do
        @entries.each_with_object({}) do |(key, entry), out|
          out[key] = entry.failure if entry.state == :failed
        end
      end
    end

    # Keys with no conclusion: the connection closed (or the wait on it was
    # cut short) before the batch's end, so they may or may not be applied
    def inconclusive
      keys_in_state(:inconclusive)
    end

    # Keys still waiting for the batch's replies to be read
    def pending
      keys_in_state(:pending)
    end

    # True once no operation is still pending
    def settled?
      @lock.synchronize { @entries.each_value.none? { |entry| entry.state == :pending } }
    end

    # The state of the operation registered for key: :pending, :confirmed,
    # :failed or :inconclusive. nil when the key wasn't registered.
    def status(key)
      @lock.synchronize { @entries[key]&.state }
    end
    alias [] status

    # Every registered key, in registration order
    def keys
      @lock.synchronize { @entries.keys }
    end

    # Registers an operation for key, returning the entry the connection
    # settles. Called by the connection as it writes the quiet request. A key
    # registered again (a retried request, or the same key set twice in one
    # batch) replaces its earlier entry.
    def register(key)
      entry = Entry.new(@lock)
      @lock.synchronize { @entries[key] = entry }
      entry
    end

    private

    def keys_in_state(state)
      @lock.synchronize do
        @entries.each_with_object([]) do |(key, entry), out|
          out << key if entry.state == state
        end
      end
    end
  end
end
